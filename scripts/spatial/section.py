"""Project local Gulf terrain, survey stations and facilities onto an A–B section."""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
import shapely

from .facilities import FacilityVersionChanged, facility_snapshot, facility_versions
from .geodesic import (
    DISTANCE_TOLERANCE_M, GEOD, GeodesicSegments, LonLat, circle_bounds, densify,
)
from .wells import BathymetryVersionChanged, MAX_WELL_DETAILS, SurveyVersionChanged
from .profile import seabed_profile
from .terrain import BOEM_INPUTS


MAX_WIDTH_M = 10_000
MAX_LENGTH_M = 100_000
MAX_SECTION_WELLS = 100
MAX_SECTION_STATIONS = 30_000
MAX_SECTION_PIPELINE_LEGS = 30_000
_M_PER_FT = 0.3048
_EPS = DISTANCE_TOLERANCE_M
# The ellipsoidal distance minimum flattens near the foot at large lateral offsets.
_ENDPOINT_TOLERANCE_M = 0.01
_MSL_SOURCES = {*BOEM_INPUTS, "gebco"}


class SectionLine:
    def __init__(self, points: list[LonLat], width_m: float):
        self.points = points
        self.width_m = width_m
        # Use the same numerical projection after reversal. Change only the coordinates' signs/origin.
        self.start, self.end = sorted(points)
        self.reversed = points[0] != self.start
        azimuth, back, self.length_m = GEOD.inv(*self.start, *self.end)
        if not _EPS < self.length_m <= MAX_LENGTH_M:
            raise ValueError("Draw a section between two distinct points no more than 100 km apart.")
        if not 1 <= width_m <= MAX_WIDTH_M:
            raise ValueError("Section width must be 1 to 10,000 m on each side.")
        self.midpoint = GEOD.fwd(*self.start, azimuth, self.length_m / 2)[:2]
        self.bearing = GEOD.inv(*self.midpoint, *self.end)[0]
        # Projection onto the extended geodesic distinguishes a station past an end from one beside it.
        self.extension = MAX_LENGTH_M
        before = GEOD.fwd(*self.start, azimuth + 180, self.extension)[:2]
        after = GEOD.fwd(*self.end, back + 180, self.extension)[:2]
        self.axis = GeodesicSegments([before], [after])
        self.corridor = shapely.box(0, -width_m, self.length_m, width_m)
        self.centerline = densify(points, 1000)

    def bounds(self, padding_m: float = 0) -> tuple[float, float, float, float]:
        # Every point on the geodesic is within half a step of a centerline vertex.
        step = self.length_m / (len(self.centerline) - 1)
        radius = step / 2 + padding_m + _EPS
        west, south, east, north = circle_bounds(np.asarray(self.centerline), radius).T
        return west.min(), south.min(), east.max(), north.max()

    def side(self, points: np.ndarray) -> np.ndarray:
        """Sign of the point relative to the oriented geodesic through the midpoint."""
        if len(points) == 1:
            azimuth, _, distance = GEOD.inv(*self.midpoint, *points[0].tolist())
        else:
            mid = np.broadcast_to(self.midpoint, points.shape)
            azimuth, _, distance = GEOD.inv(mid[:, 0].copy(), mid[:, 1].copy(), *points.T)
        return np.atleast_1d(distance * np.sin(np.deg2rad(self.bearing - azimuth)))

    def project_many(self, points: list[LonLat]) -> list[dict]:
        if not points:
            return []
        positions = np.asarray(points, dtype=float)
        starts = np.broadcast_to(self.axis.starts, positions.shape)
        ends = np.broadcast_to(self.axis.ends, positions.shape)
        feet, offsets = self.axis.nearest_points(
            np.zeros(len(points), dtype=np.int64), positions,
            self.axis.distances_from(positions, starts), self.axis.distances_from(positions, ends),
        )
        distances = self.axis.distances_from(starts, feet) - self.extension
        offsets *= np.sign(self.side(positions))
        endpoint_tolerance = min(_ENDPOINT_TOLERANCE_M, self.length_m / 4)
        distances = np.where(np.abs(distances) <= endpoint_tolerance, 0.0, distances)
        distances = np.where(np.abs(distances - self.length_m) <= endpoint_tolerance, self.length_m, distances)
        offsets = np.where(np.abs(offsets) <= _EPS, 0.0, offsets)
        offsets = np.where(np.abs(np.abs(offsets) - self.width_m) <= _EPS, np.sign(offsets) * self.width_m, offsets)
        if self.reversed:
            distances = self.length_m - distances
            offsets = -offsets
        return [
            {"longitude": float(x), "latitude": float(y), "distance_m": float(distance), "offset_m": float(offset)}
            for (x, y), distance, offset in zip(positions, distances, offsets, strict=True)
        ]

    def includes(self, point: dict) -> bool:
        return (
            -_EPS <= point["distance_m"] <= self.length_m + _EPS
            and abs(point["offset_m"]) <= self.width_m + _EPS
        )



def _station(md, tvd, rkb, position: dict, *, interpolated: bool = False) -> dict:
    return {
        **position, "md_ft": md, "tvd_ft": tvd,
        "elevation_m": (rkb - tvd) * _M_PER_FT if rkb is not None and tvd is not None else None,
        "interpolated": interpolated,
    }


def _valid_station(lon, lat, md, tvd) -> bool:
    return all(value is not None and math.isfinite(value) for value in (lon, lat, md, tvd)) and md >= 0


def _interpolate(first: dict, second: dict, ratio: float, rkb) -> dict:
    start = (first["longitude"], first["latitude"])
    end = (second["longitude"], second["latitude"])
    azimuth, _, distance = GEOD.inv(*start, *end)
    lon, lat, _ = GEOD.fwd(*start, azimuth, distance * ratio)
    return _station(
        first["md_ft"] + ratio * (second["md_ft"] - first["md_ft"]),
        first["tvd_ft"] + ratio * (second["tvd_ft"] - first["tvd_ft"]),
        rkb, {"longitude": lon, "latitude": lat}, interpolated=True,
    )


def _clip_track(axis: SectionLine, stations: list[dict | None], rkb) -> list[dict | None]:
    def xy(point):
        return point["distance_m"], point["offset_m"]

    pieces = []
    previous = None
    for station in stations:
        if station is None:
            previous = None
            continue
        inside = axis.includes(station)
        if previous is not None and station["md_ft"] > previous["md_ft"]:
            was_inside = axis.includes(previous)
            if was_inside and inside:
                pieces.append(station)
                previous = station
                continue
            a, b = xy(previous), xy(station)
            if a != b:
                segment = shapely.LineString([a, b])
                hit = segment.intersection(axis.corridor)
                if not hit.is_empty:
                    ends = sorted(
                        ((segment.project(shapely.Point(p), normalized=True), p) for p in hit.coords),
                    )
                    if not was_inside and pieces and pieces[-1] is not None:
                        pieces.append(None)
                    for ratio, (distance, offset) in ends:
                        if 0 < ratio < 1:
                            clipped = _interpolate(previous, station, ratio, rkb)
                            pieces.append({**clipped, "distance_m": distance, "offset_m": offset})
                    if inside:
                        pieces.append(station)
                    previous = station
                    continue
        if inside:
            if pieces and pieces[-1] is not None:
                pieces.append(None)
            pieces.append(station)
        previous = station
    return pieces


@lru_cache(maxsize=2)
def _section_wells(
    points: tuple[LonLat, LonLat], width_m: float, repository, release: str, max_wells: int,
) -> tuple[list[dict], dict[str, list]]:
    """Reuse clipped survey data when only the terrain sampling or source changes."""
    axis = SectionLine(list(points), width_m)
    selected = repository.section_candidates(axis.points, axis.width_m)
    if len(selected) > MAX_WELL_DETAILS:
        raise ValueError("Narrow or shorten the section to reduce the survey search area.")
    if not selected:
        return [], {}

    response = repository.tracks(sorted(selected))
    if release != response["survey_version"]:
        raise SurveyVersionChanged("Survey inputs changed. Retry the section.")
    tracks = response["tracks"]
    if sum(len(track["stations"]) for track in tracks) > MAX_SECTION_STATIONS:
        raise ValueError(f"Narrow or shorten the section (limit {MAX_SECTION_STATIONS:,} survey stations).")

    wells, full_tracks = [], {}
    for track in tracks:
        row = selected[track["api"]]
        stations = track.pop("stations")
        rkb = track["msl_rkb_ft"]
        valid = [_valid_station(*station) for station in stations]
        points = [(row["longitude"], row["latitude"])] + [
            (station[0], station[1]) for station, keep in zip(stations, valid, strict=True) if keep
        ]
        projected = iter(axis.project_many(points))
        head = next(projected)
        full_track = [
            _station(md, tvd, rkb, next(projected)) if keep else None
            for (_, _, md, tvd), keep in zip(stations, valid, strict=True)
        ]
        clipped = _clip_track(axis, full_track, rkb)
        if not axis.includes(head):
            head = None
        if not head and not clipped:
            continue
        full_tracks[row["api"]] = full_track
        wells.append({**track, "well_name": row["well_name"], "wellhead": head, "track": clipped})
        if len(wells) > max_wells:
            raise ValueError(f"Narrow or shorten the section (limit {max_wells} wells).")
    return wells, full_tracks


def _shoe_position(axis: SectionLine, track: list[dict | None], md: float, rkb: float) -> tuple[dict | None, str]:
    previous = None
    matches = []
    for point in track:
        if point is not None:
            if point["md_ft"] == md:
                matches.append(point)
            elif previous is not None and previous["md_ft"] < md < point["md_ft"]:
                ratio = (md - previous["md_ft"]) / (point["md_ft"] - previous["md_ft"])
                position = _interpolate(previous, point, ratio, rkb)
                matches.append({**position, **axis.project_many([(position["longitude"], position["latitude"])])[0]})
        previous = point
    if len(matches) != 1:
        return None, "outside_survey" if not matches else "ambiguous_survey"
    point = matches[0]
    return (point, "projected") if axis.includes(point) else (None, "outside_section")


def _casing_shoes(axis: SectionLine, rows: list[dict], well: dict, track: list[dict | None]) -> list[dict]:
    shoes = []
    for row in rows:
        if row["interval_type_code"] not in {"C", "L"}:
            continue
        md = row["bottom_depth"]
        rkb = well["msl_rkb_ft"]
        position = None
        if row.get("ambiguous_depth"):
            status = "ambiguous_depth"
        elif md is None or not math.isfinite(md) or md <= 0:
            md, status = None, "missing_depth"
        elif rkb is None:
            status = "unknown_datum"
        else:
            position, status = _shoe_position(axis, track, md, rkb)
        shoes.append({
            "source": "war", "record_id": row["record_id"], "record_date": row["record_date"],
            "interval_type_code": row["interval_type_code"], "interval_name": row["interval_name"],
            "casing_size_in": row["casing_size_source"], "md_ft": md, "reported_tvd_ft": row["bottom_tvd"],
            "status": status, "position": position,
        })
    return shoes


def _pipeline_hit(axis: SectionLine, start: LonLat, end: LonLat, side_start: float) -> LonLat:
    """Locate a bracketed intersection on the pipeline's WGS84 geodesic leg."""
    azimuth, _, length = GEOD.inv(*start, *end)
    low, high = 0.0, length
    while high - low > _EPS:
        midpoint = (low + high) / 2
        point = GEOD.fwd(*start, azimuth, midpoint)[:2]
        side = axis.side(np.asarray([point]))[0]
        if (side > 0) == (side_start > 0):
            low = midpoint
        else:
            high = midpoint
    return GEOD.fwd(*start, azimuth, (low + high) / 2)[:2]


def _section_facilities(axis: SectionLine, pipelines, platforms) -> tuple[list[dict], list[dict], list[str]]:
    versions, (pipes, structures, _, _) = facility_snapshot(pipelines, platforms)
    west, south, east, north = axis.bounds(axis.width_m)
    positions = structures.positions
    ids = np.flatnonzero(
        structures.available & (west <= positions[:, 0]) & (positions[:, 0] <= east)
        & (south <= positions[:, 1]) & (positions[:, 1] <= north)
    )
    projections = axis.project_many([tuple(p) for p in positions[ids]])
    platforms_in_section = [
        {**structures.records[index], **point}
        for index, point in zip(ids, projections, strict=True) if axis.includes(point)
    ]

    west, south, east, north = axis.bounds()
    candidates = np.flatnonzero(
        (pipes.west <= east) & (pipes.east >= west) & (pipes.south <= north) & (pipes.north >= south)
    )
    if len(candidates) > MAX_SECTION_PIPELINE_LEGS:
        raise ValueError("Shorten the section to check fewer pipeline legs.")
    segments = pipes.segments
    intersections = []
    overlaps = {}
    if len(candidates):
        start_sides, end_sides = axis.side(segments.starts[candidates]), axis.side(segments.ends[candidates])
        start_sides[np.abs(start_sides) <= _EPS] = 0
        end_sides[np.abs(end_sides) <= _EPS] = 0
        crossing = (start_sides * end_sides <= 0) & (segments.length[candidates] > _EPS)
        for index, start_side, end_side in zip(
            candidates[crossing], start_sides[crossing], end_sides[crossing], strict=True,
        ):
            start, end = tuple(segments.starts[index]), tuple(segments.ends[index])
            record = pipes.records[segments.owners[index]]
            if start_side == end_side == 0:
                low, high = sorted(p["distance_m"] for p in axis.project_many([start, end]))
                if low < axis.length_m and high > 0:
                    overlaps.setdefault(record["segment_number"], []).append((low, high))
                continue
            point = start if start_side == 0 else end if end_side == 0 else _pipeline_hit(axis, start, end, start_side)
            intersections.append((record, point))

    crossings_by_point = {}
    for (record, _), position in zip(intersections, axis.project_many([p for _, p in intersections]), strict=True):
        if not -_EPS <= position["distance_m"] <= axis.length_m + _EPS:
            continue
        segment = record["segment_number"]
        # A leg entering or leaving a collinear run shares its end, not an isolated crossing.
        if any(lo - _EPS <= position["distance_m"] <= hi + _EPS for lo, hi in overlaps.get(segment, ())):
            continue
        key = segment, round(position["distance_m"], 3)
        position.pop("offset_m")
        crossings_by_point[key] = {**record, **position, "elevation_m": None}
    if versions != facility_versions(pipelines, platforms):
        raise FacilityVersionChanged("Facility geometry changed. Retry the section.")

    warnings = []
    if versions[0] is None:
        warnings.append("The pipeline geodatabase is unavailable. Pipeline crossings are omitted.")
    if versions[1] is None:
        warnings.append("The platform geodatabase is unavailable. Platform positions are omitted.")
    if not pipes.available.all() or not structures.available.all():
        warnings.append("Excluded facilities with missing geometry or unsupported coordinates.")
    if overlaps:
        warnings.append("A pipeline overlaps the section line. Only discrete crossings are listed.")
    return (
        sorted(platforms_in_section, key=lambda row: row["distance_m"]),
        sorted(crossings_by_point.values(), key=lambda row: row["distance_m"]),
        warnings,
    )


def engineering_section(
    terrain, gulf_wells, evidence, pipelines, platforms, *, points, width_m, spacing_m, source,
) -> dict:
    axis = SectionLine(points, width_m)
    version = terrain.version
    # Anchor the native samples to the same endpoint in either direction.
    profile = seabed_profile(terrain, [[axis.start, axis.end]], spacing_m, source, include_vertices=True)
    if axis.reversed:
        profile["samples"].reverse()
        grade = None
        for sample in profile["samples"]:
            sample["distance_m"] = axis.length_m - sample["distance_m"]
            old_grade = sample["grade_deg"]
            sample["grade_deg"] = grade
            grade = -old_grade if old_grade is not None else None
    native_only = False
    for sample in profile["samples"]:
        datum = sample.get("vertical_datum")
        compatible = datum in {"Mean sea level", "MSL"} if datum is not None else sample["source"] in _MSL_SOURCES
        sample["section_elevation_m"] = sample["elevation_m"] if compatible else None
        native_only |= not compatible and sample["elevation_m"] is not None
    warnings = list(terrain.source_warnings(source))
    if native_only:
        warnings.append("The MSL section omits terrain samples whose native datum differs from MSL or is unknown.")
    release = gulf_wells.survey_version
    wells, full_tracks = _section_wells((points[0], points[1]), width_m, gulf_wells, release, MAX_SECTION_WELLS)
    casing = evidence.war_casing_rows(list(full_tracks)) if wells else {}
    if casing is None:
        warnings.append("WAR casing specifications or depth records are unavailable. Casing shoes are omitted.")
        casing = {}
    wells_with_casing = []
    for well in wells:
        api = well["api"]
        shoes = _casing_shoes(axis, casing.get(api, []), well, full_tracks[api])
        wells_with_casing.append({**well, "casing_shoes": shoes})
    structures, crossings, facility_warnings = _section_facilities(axis, pipelines, platforms)
    warnings.extend(facility_warnings)
    if terrain.version != version:
        raise BathymetryVersionChanged("Bathymetry changed during sampling. Retry the section.")
    if gulf_wells.survey_version != release:
        raise SurveyVersionChanged("Survey inputs changed. Retry the section.")
    return {
        "version": version, "survey_version": release, "width_m": width_m, "vertical_reference": "MSL",
        "warnings": warnings, "profile": profile, "wells": wells_with_casing,
        "platforms": structures, "pipeline_crossings": crossings,
    }
