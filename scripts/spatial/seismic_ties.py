"""Screen local seismic well ties against published survey and marker records."""

from __future__ import annotations

import duckdb
import numpy as np
from pyarrow import ArrowException
from scipy.spatial import cKDTree

from spatial.seismic_markers import Marker, geology_rows, reported_markers
from spatial.seismic_section import GEOD, distances_between
from spatial.wells import SpatialWells, wellheads
from well_research_core import ResearchDataError
from well_research_msl import survey_version


def _velocity_curve(rows):
    dates = {date for date, _, _ in rows}
    if len(dates) != 1 or None in dates:
        return None
    points = np.array([(depth, time) for _, depth, time in rows], dtype=float)
    if not np.isfinite(points).all() or np.any(points < 0):
        return None
    points = np.unique(points, axis=0)
    if len(points) < 2 or np.any(points[0] != 0) or np.any(np.diff(points, axis=0) <= 0):
        return None
    return dates.pop(), points.T


def _well_time(curve, depth):
    _, (depths, times) = curve
    index = np.searchsorted(depths, depth)
    if index < len(depths) and depths[index] == depth:
        return float(times[index])
    if index == 0 or index == len(depths):
        return None
    width = depths[index] - depths[index - 1]
    duration = times[index] - times[index - 1]
    if width > 1000 or not 3500 <= width * 1000 / duration <= 30000:
        return None
    return float(times[index - 1] + (depth - depths[index - 1]) * duration / width)


def _marker_location(stations, depths, marker):
    md, tvd = marker.md_ft, marker.tvd_ft
    if md is None or not np.isfinite(md) or md <= 0 or (tvd is not None and not np.isfinite(tvd)):
        return None
    index = np.searchsorted(depths, md)
    if index < len(stations) and depths[index] == md:
        lon, lat, _, survey_tvd = stations[index]
    else:
        if index == 0 or index == len(stations):
            return None
        a_lon, a_lat, a_md, a_tvd = stations[index - 1]
        b_lon, b_lat, b_md, b_tvd = stations[index]
        a, b = (a_lon, a_lat, a_tvd), (b_lon, b_lat, b_tvd)
        if not np.isfinite(np.asarray(a + b, dtype=float)).all() or b_md - a_md > 500:
            return None
        fraction = (md - a_md) / (b_md - a_md)
        survey_tvd = a_tvd + fraction * (b_tvd - a_tvd)
        bearing, _, length = GEOD.inv(a_lon, a_lat, b_lon, b_lat)
        lon, lat, _ = GEOD.fwd(a_lon, a_lat, bearing, fraction * length)
    if not np.isfinite(np.asarray((lon, lat, survey_tvd), dtype=float)).all():
        return None
    if tvd is not None and abs(tvd - survey_tvd) > 5:
        return None
    return lon, lat, survey_tvd if tvd is None else tvd


def _sphere(xy):
    lon, lat = np.radians(xy).T
    return np.column_stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)))


def _locator(section):
    active = np.flatnonzero(section.live & np.isfinite(section.positions).all(axis=1))
    if not len(active):
        return None
    tree = cKDTree(_sphere(section.positions[active]))

    def locate(position):
        point = _sphere(np.array([position]))[0]
        nearest, _ = tree.query(point)
        # WGS84's largest/smallest curvature radius ratio bounds the angular
        # distance ratio, and thus the chord ratio, for any closer trace.
        radius = nearest * (GEOD.a / GEOD.b) ** 3 + 1e-12
        nearby = active[tree.query_ball_point(point, radius)]
        distances = distances_between(np.broadcast_to(position, (len(nearby), 2)), section.positions[nearby])
        closest = np.lexsort((nearby, distances))[0]
        index = nearby[closest]
        return {
            "position_number": int(index) + 1, "trace_number": int(section.ordinals[index]) + 1,
            "distance_m": float(distances[closest]), "section_distance_m": float(section.distances[index]),
        }

    return locate


def _calibration(data_dir, apis, vertical):
    is_time = vertical["domain"] == "time"
    compatible = ((is_time and vertical["unit"] == "ms" and vertical.get("time_reference") in {"one_way", "two_way"})
                  or (vertical["domain"] == "depth" and vertical["unit"] in {"m", "ft"}))
    if not compatible or str(vertical.get("datum")).casefold() != "msl":
        return {}, {}, None, [], []

    wells = SpatialWells(data_dir)
    datasets = ["azimuth", "points"]
    warnings = []
    try:
        survey = wells.tracks(apis)
    except (OSError, ResearchDataError, duckdb.Error, ArrowException):
        return {}, {}, None, datasets, ["Published directional surveys are unavailable for a calibrated seismic tie."]
    tracks = {track["api"]: track for track in survey["tracks"] if track["msl_display_level"] == "strict"}
    curves = {}
    if is_time and tracks:
        datasets.append("velocity_stations")
        try:
            rows = geology_rows(data_dir, tracks, "velocity")
        except (OSError, ResearchDataError, duckdb.Error):
            warnings.append("Published velocity surveys are unavailable for a seismic time tie.")
        else:
            grouped = {api: [] for api in tracks}
            for api, date, depth, time in rows:
                grouped[api].append((date, depth, time))
            curves = {api: curve for api, values in grouped.items() if (curve := _velocity_curve(values)) is not None}
    return tracks, curves, survey["survey_version"], datasets, warnings


def _tie_points(track, curve, markers, section, locate, tolerance, vertical):
    stations = track["stations"]
    rkb = track["msl_rkb_ft"]
    targets = [(lon, lat, tvd, Marker("trajectory", "directional_survey", md, tvd)) for lon, lat, md, tvd in stations
               if np.isfinite(np.asarray((lon, lat, md, tvd), dtype=float)).all()]
    depths = [row[2] for row in stations]
    for group in markers:
        locations = [_marker_location(stations, depths, marker) for marker in group]
        if all(point is not None and point[2] - rkb >= marker.minimum_subsea_ft
               for point, marker in zip(locations, group, strict=True)):
            targets.extend((*point, marker) for point, marker in zip(locations, group, strict=True))

    points = []
    for lon, lat, tvd, marker in targets:
        match = locate((lon, lat))
        if match["distance_m"] > tolerance:
            continue
        depth = tvd - rkb
        if curve is not None:
            value = _well_time(curve, depth)
            if value is not None and vertical.get("time_reference") == "two_way":
                value *= 2
        else:
            value = depth * (0.3048 if vertical["unit"] == "m" else 1)
        if value is not None and section.start <= value <= section.end:
            points.append({**match, "vertical": value, "subsea_depth_ft": depth, "measured_depth_ft": marker.md_ft,
                           "kind": marker.kind, "source": marker.source, "source_record_ids": marker.record_ids,
                           "label": marker.label})
    return points


def well_ties(data_dir, apis, volume, section):
    initial_version = survey_version(data_dir)
    if any(data_dir.glob(".etl-rollback-*")):
        raise ResearchDataError("Survey data is being published. Retry the query.")
    datasets = ["boreholes"]
    warnings = []
    try:
        positions, operation = wellheads(data_dir, apis)
    except ResearchDataError:
        positions, operation = {}, None
        warnings.append("Published Gulf wellhead coordinates are unavailable.")
    locate = _locator(section)
    vertical = volume["vertical"]
    tracks, curves, version = {}, {}, None
    if locate is not None:
        tracks, curves, version, inputs, notes = _calibration(data_dir, apis, vertical)
        datasets.extend(inputs)
        warnings.extend(notes)
    calibrated = {api: track for api, track in tracks.items() if vertical["domain"] == "depth" or api in curves}
    markers, inputs, notes = reported_markers(data_dir, calibrated)
    datasets.extend(inputs)
    warnings.extend(notes)

    tolerance = min(100, max(15, 1.5 * (volume.get("trace_spacing_m") or 0)))
    result = []
    for api in apis:
        position = positions.get(api)
        surface = locate(position) if position and locate else None
        track = calibrated.get(api)
        curve = curves.get(api)
        points = _tie_points(track, curve, markers[api], section, locate, tolerance, vertical) if track else []
        if points:
            status = "tied"
        elif position is None:
            status = "well_coordinates_unavailable"
        elif surface is None:
            status = "section_coordinates_unavailable"
        elif surface["distance_m"] > tolerance:
            status = "off_section"
        elif track:
            status = "no_compatible_calibrated_points"
        else:
            status = "calibration_unavailable"
        lon, lat = position or (None, None)
        result.append({
            "api": api, "longitude": lon, "latitude": lat, "wellhead_coordinate_operation": operation,
            "survey_version": version, "msl_rkb_ft": track["msl_rkb_ft"] if track else None,
            "velocity_survey_date": curve[0] if curve else None,
            "status": status, "tolerance_m": tolerance, "wellhead_nearest_live_trace": surface, "points": points,
        })
    if (version not in (None, initial_version) or survey_version(data_dir) != initial_version
            or any(data_dir.glob(".etl-rollback-*"))):
        raise ResearchDataError("Published directional survey inputs changed during the query.")
    return result, datasets, warnings
