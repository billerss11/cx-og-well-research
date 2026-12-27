"""Numerical survey crossings of the desktop's source-aware terrain surface."""

from __future__ import annotations

import math
from functools import cmp_to_key

import numpy as np


_PARAMETER_EPS = 1e-12
_HEIGHT_EPS_M = 1e-8
_WGS84_A = 6378137
_WGS84_E2 = 0.0066943799901413165
SOURCE_IDS = (None, "boem_east", "boem_west", "gebco", "bluetopo", "bluetopo_interpolated")


def grid_values(terrain, bounds, size, source):
    from .terrain import vdatum_offsets

    west, south, east, north = bounds
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError("Expected a nonempty WGS84 extent.")
    longitude, latitude = np.meshgrid(np.linspace(west, east, size), np.linspace(north, south, size))
    elevation, sources = terrain.grid(longitude, latitude, source)
    native = elevation, sources
    if not source.startswith("bluetopo"):
        return longitude, latitude, native, None, None, 0
    blue = sources >= 4
    offsets = vdatum_offsets(terrain.vdatum_grid, longitude[blue], latitude[blue])
    heights, codes = elevation.copy(), sources.copy()
    heights[blue] += offsets if offsets is not None else np.nan
    missing = blue & ~np.isfinite(heights)
    codes[missing] = 0
    if source == "bluetopo_auto" and missing.any():
        heights[missing], codes[missing] = terrain.grid(longitude[missing], latitude[missing], "auto")
    model = "NOAA/NOS VDatum 4.9" if offsets is not None else None
    return longitude, latitude, native, (heights, codes), model, int(missing.sum())


class TangentPlane:
    def __init__(self, bounds):
        west, south, east, north = bounds
        self.lon0 = math.radians((west + east) / 2)
        lat0 = math.radians((south + north) / 2)
        self.sin0, self.cos0 = math.sin(lat0), math.cos(lat0)
        normal0 = _WGS84_A / math.sqrt(1 - _WGS84_E2 * self.sin0 ** 2)
        self.radial0 = normal0 * self.cos0
        self.polar0 = normal0 * (1 - _WGS84_E2) * self.sin0

    def project(self, lon, lat, height):
        lat = np.deg2rad(lat)
        delta = np.deg2rad(lon) - self.lon0
        sin_lat = np.sin(lat)
        normal = _WGS84_A / np.sqrt(1 - _WGS84_E2 * sin_lat ** 2)
        radial = normal * np.cos(lat)
        polar = normal * (1 - _WGS84_E2) * sin_lat
        return np.stack((
            radial * np.sin(delta), height,
            self.sin0 * (radial * np.cos(delta) - self.radial0) - self.cos0 * (polar - self.polar0),
        ), axis=-1)

    def unproject(self, x, z):
        radial = self.radial0 + z * self.sin0
        polar = self.polar0 - z * self.cos0
        axis_ratio = 1 - _WGS84_E2
        a = self.cos0 ** 2 + self.sin0 ** 2 / axis_ratio
        b = radial * self.cos0 + polar * self.sin0 / axis_ratio
        c = radial ** 2 + x ** 2 + polar ** 2 / axis_ratio - _WGS84_A ** 2
        discriminant = b ** 2 - a * c
        if discriminant < 0:
            return None, None
        offset = -c / (b + math.sqrt(discriminant))
        r = radial + offset * self.cos0
        p = polar + offset * self.sin0
        return (
            (math.degrees(self.lon0 + math.atan2(x, r)) + 540) % 360 - 180,
            math.degrees(math.atan2(p, math.hypot(x, r) * axis_ratio)),
        )


def terrain_triangles(plane, lon, lat, elevation, source):
    # Vertex precision and face order match the desktop's Float32 terrain data.
    points = plane.project(lon, lat, elevation).astype(np.float32).reshape(-1, 3).astype(float)
    size = source.shape[1]
    indices = np.arange(source.size).reshape(source.shape)
    a = indices[:-1, :-1].ravel()
    b, c, d = a + 1, a + size, a + size + 1
    codes = np.where(np.isfinite(elevation) & (source >= 1) & (source <= 5), source, 0).ravel()
    families = np.minimum(codes, 4)
    alternate = (families[a] == families[d]) & (families[b] != families[c])
    triangles = np.stack(
        (a, c, np.where(alternate, d, b), np.where(alternate, a, b), np.where(alternate, d, c), np.where(alternate, b, d)),
        axis=-1,
    ).reshape(-1, 3)
    f = families[triangles]
    valid = (f[:, 0] != 0) & (f[:, 0] == f[:, 1]) & (f[:, 0] == f[:, 2])
    triangles = triangles[valid]
    return points[triangles], codes[triangles].max(axis=1)


def _leg_spans(start, end, triangles, sources, lo, hi):
    ends = np.array([start[[0, 2]], end[[0, 2]]])
    candidates = (lo <= ends.max(axis=0)).all(axis=1) & (hi >= ends.min(axis=0)).all(axis=1)
    for i in np.flatnonzero(candidates):
        a, b, c = triangles[i]
        bx, _, bz = b - a
        cx, _, cz = c - a
        area = bx * cz - bz * cx
        if area == 0:
            continue
        x, z = (ends - a[[0, 2]]).T
        u, v = (x * cz - z * cx) / area, (bx * z - bz * x) / area
        weights = np.column_stack((1 - u - v, u, v))
        weights[np.abs(weights) < _PARAMETER_EPS] = 0
        left, right = weights
        if np.any((left < 0) & (right < 0)):
            continue
        enter, leave = left < 0, right < 0
        first = float(np.max(left[enter] / (left[enter] - right[enter]), initial=0))
        last = float(np.min(left[leave] / (left[leave] - right[leave]), initial=1))
        if last - first <= _PARAMETER_EPS:
            continue
        gap = np.array([start[1], end[1]]) - a[1] - u * (b[1] - a[1]) - v * (c[1] - a[1])
        first_gap, last_gap = gap[0] + (gap[1] - gap[0]) * np.array([first, last])
        yield (first, last,
               first_gap if abs(first_gap) > _HEIGHT_EPS_M else 0,
               last_gap if abs(last_gap) > _HEIGHT_EPS_M else 0,
               int(sources[i]))


def _span_order(a, b):
    if abs(a[0] - b[0]) <= _PARAMETER_EPS and abs(a[1] - b[1]) <= _PARAMETER_EPS:
        return b[4] - a[4]
    return (a[0] > b[0]) - (a[0] < b[0])


def survey_seabed(track, plane, triangles, sources):
    rkb = track["msl_rkb_ft"]
    if rkb is None or len(track["stations"]) < 2:
        return {"crossings": [], "intervals": []}
    horizontal = triangles[:, :, [0, 2]]
    lo, hi = horizontal.min(axis=1), horizontal.max(axis=1)
    crossings, intervals = [], []
    previous = side = None
    last_source = 0
    part = -1
    for index, (lon, lat, md, tvd, *_) in enumerate(track["stations"]):
        if any(value is None or not math.isfinite(value) for value in (lon, lat, tvd)):
            previous = side = None
            last_source = 0
            continue
        end = plane.project(lon, lat, rkb * 0.3048 - tvd * 0.3048)
        if previous is None:
            previous = end, md, index
            part += 1
            continue
        start, from_md, from_station = previous
        if np.array_equal(start, end):
            continue
        previous = end, md, index
        cursor = 0.0
        leg_length = float(np.linalg.norm(end - start))
        spans = sorted(_leg_spans(start, end, triangles, sources, lo, hi), key=cmp_to_key(_span_order))

        def interpolate(parameter):
            x, y, z = start + parameter * (end - start)
            lon, lat = plane.unproject(x, z)
            return {
                "longitude": lon, "latitude": lat, "elevation_m": float(y),
                "md_ft": from_md + parameter * (md - from_md) if from_md is not None and md is not None else None,
                "from_station": from_station, "to_station": index, "leg_fraction": float(parameter),
            }

        def append(incoming, limit, source):
            nonlocal cursor, side, last_source
            if limit <= cursor:
                return
            if incoming and side and side != incoming:
                crossings.append({
                    **interpolate(cursor),
                    "direction": "above_to_below" if incoming < 0 else "below_to_above",
                    "source": SOURCE_IDS[max(source, last_source)],
                })
            if incoming is None or incoming:
                side = incoming
            kind = "unknown" if incoming is None else "below" if incoming < 0 else "above"
            interval = intervals[-1] if intervals else None
            if interval is None or interval["survey_part"] != part or interval["kind"] != kind:
                interval = {"survey_part": part, "kind": kind, "start": interpolate(cursor), "length_m": 0.0}
                intervals.append(interval)
            interval["end"] = interpolate(limit)
            interval["length_m"] += float(limit - cursor) * leg_length
            cursor, last_source = limit, source

        for first, last, first_gap, last_gap, source in spans:
            if last <= cursor + _PARAMETER_EPS:
                continue
            if first > cursor + _PARAMETER_EPS:
                append(None, first, 0)
            if first_gap * last_gap < 0:
                hit = first + (last - first) * first_gap / (first_gap - last_gap)
                append(1 if first_gap > 0 else -1, hit, source)
            append(int(np.sign(last_gap or first_gap)), 1 if last >= 1 - _PARAMETER_EPS else last, source)
        append(None, 1, 0)
    return {"crossings": crossings, "intervals": intervals}
