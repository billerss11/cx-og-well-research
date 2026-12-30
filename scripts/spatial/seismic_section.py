"""Calculate bounded numerical summaries from indexed SEG-Y sections."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from pyproj import CRS, Transformer
from pyproj.exceptions import ProjError

from spatial.coordinates import GulfCoordinates
from spatial.geodesic import GEOD
from spatial.seismic_index import TRACE_DTYPE
from well_research_core import ResearchDataError


@dataclass
class Section:
    ordinals: np.ndarray
    positions: np.ndarray
    live: np.ndarray
    distances: np.ndarray
    start: float
    end: float


def _transect(volume, grid, start, end, limit, grid_path):
    azimuth, _, length = GEOD.inv(*start, *end)
    if length <= 0:
        raise ValueError("Choose distinct transect endpoints.")
    spacing = volume.get("trace_spacing_m") or 25
    stations = np.linspace(0, length, min(limit, max(2, int(np.ceil(length / spacing)) + 1)))
    lon, lat, _ = GEOD.fwd(np.full(stations.size, start[0]), np.full(stations.size, start[1]),
                            np.full(stations.size, azimuth), stations)
    source = CRS.from_user_input(volume["source_crs"])
    if not (source.is_geographic or source.is_projected):
        raise ResearchDataError("Local seismic index needs a geographic or projected CRS.")
    # Match the datum selection used to build the version 1 affine index.
    nad27 = source.geodetic_crs.to_epsg() == 4267
    operation = None
    if nad27:
        coordinates = GulfCoordinates(grid_path)
        lon, lat = coordinates.wgs84_to_gulf_gis(lon, lat)
        operation = coordinates.operation["code"]
    transform = Transformer.from_crs(4267 if nad27 else 4326, source, always_xy=True, allow_ballpark=False)
    native = np.column_stack(transform.transform(lon, lat))
    if operation is None:
        operation = transform.description
        if operation == "unavailable until proj_trans is called":
            try:
                operation = transform.get_last_used_operation().description
            except ProjError:
                operation = "PROJ transform from WGS84 to the stored source CRS"
    model = np.asarray(volume["affine"])
    il, xl = np.rint((native - model[2]) @ np.linalg.inv(model[:2])).T
    inside = (0 <= il) & (il < grid.shape[0]) & (0 <= xl) & (xl < grid.shape[1])
    ordinals = np.full(stations.size, -1, dtype=np.int64)
    ordinals[inside] = grid[il[inside].astype(int), xl[inside].astype(int)]
    return ordinals, stations, operation


def _ordinals(folder, volume, mode, number, start, end, limit, grid_path):
    if mode == "trace":
        if not 1 <= number <= volume["trace_count"]:
            raise ValueError("Trace number is outside this volume.")
        return np.array([number - 1]), None, None
    if mode == "line":
        return np.arange(volume["trace_count"]), None, None
    try:
        grid = np.load(folder / "grid.npy", mmap_mode="r", allow_pickle=False)
    except (OSError, ValueError) as error:
        raise ResearchDataError("The local seismic grid index could not be read.") from error
    if grid.shape != (len(volume["inlines"]), len(volume["crosslines"])) or grid.dtype.kind != "i":
        raise ResearchDataError("Invalid local seismic grid index.")
    if mode == "transect":
        return _transect(volume, grid, start, end, limit, grid_path)
    labels = volume["inlines"] if mode == "inline" else volume["crosslines"]
    if number not in labels:
        raise ValueError(f"{mode.capitalize()} number is outside this volume.")
    ordinals = grid[labels.index(number), :] if mode == "inline" else grid[:, labels.index(number)]
    return ordinals, None, None


def distances_between(a, b):
    if len(a) == 1:
        return np.asarray([GEOD.inv(*a[0], *b[0])[2]])
    return np.asarray(GEOD.inv(*a.T, *b.T)[2])


def _distance_along(positions):
    distances = np.full(len(positions), np.nan)
    valid = np.flatnonzero(np.isfinite(positions).all(axis=1))
    if len(valid):
        mapped = positions[valid]
        distances[valid] = np.r_[0, np.cumsum(distances_between(mapped[:-1], mapped[1:]))]
    return distances


def _statistics(values):
    valid = values[np.isfinite(values)]
    return {
        "finite_sample_count": len(valid), "nonfinite_sample_count": int(values.size - len(valid)),
        "min": float(valid.min()) if len(valid) else None,
        "max": float(valid.max()) if len(valid) else None,
        "mean": float(valid.mean()) if len(valid) else None,
        "rms": float(np.sqrt(np.mean(np.square(valid)))) if len(valid) else None,
    }


def _read_samples(folder, volume, displayed_ordinals, displayed_live, sample_indices):
    import segyio

    values = np.full((len(displayed_ordinals), len(sample_indices)), np.nan)
    try:
        with segyio.open(str(folder / "data.sgy"), "r", ignore_geometry=True, endian=volume["endian"]) as survey:
            if survey.tracecount != volume["trace_count"] or len(survey.samples) != volume["sample_count"]:
                raise ResearchDataError("Local SEG-Y differs from its stored index.")
            for index in np.flatnonzero(displayed_live):
                values[index] = survey.trace[int(displayed_ordinals[index])][sample_indices]
    except ResearchDataError:
        raise
    except (OSError, RuntimeError) as error:
        raise ResearchDataError("The indexed SEG-Y samples could not be read.") from error
    return values


def summarize_section(folder, volume, *, mode, number, start, end, max_traces, max_samples,
                      sample_number, grid_path):
    if mode not in volume["modes"]:
        raise ValueError("Section mode is unavailable for this volume.")
    try:
        traces = np.load(folder / "traces.npy", mmap_mode="r", allow_pickle=False)
    except (OSError, ValueError) as error:
        raise ResearchDataError("The local seismic trace index could not be read.") from error
    if traces.shape != (volume["trace_count"],) or traces.dtype != TRACE_DTYPE:
        raise ResearchDataError("Invalid local seismic trace index.")
    try:
        ordinals, distances, operation = _ordinals(folder, volume, mode, number, start, end, max_traces, grid_path)
    except (OSError, np.linalg.LinAlgError, ProjError) as error:
        raise ResearchDataError("The local seismic grid or its coordinate operation could not be read.") from error
    if np.any((ordinals < -1) | (ordinals >= len(traces))):
        raise ResearchDataError("Local grid contains out-of-range trace numbers.")
    existing = ordinals >= 0
    positions = np.full((len(ordinals), 2), np.nan)
    positions[existing] = traces["xy"][ordinals[existing]]
    positions[np.any(np.abs(positions) > [180, 90], axis=1)] = np.nan
    live = np.zeros(len(ordinals), dtype=bool)
    live[existing] = traces["live"][ordinals[existing]]
    if distances is None:
        distances = _distance_along(positions)

    displayed = np.linspace(0, len(ordinals) - 1, min(len(ordinals), max_traces), dtype=int)
    sample_count = volume["sample_count"]
    if sample_number is not None and not 1 <= sample_number <= sample_count:
        raise ValueError("Sample number is outside this volume.")
    indices = (np.array([sample_number - 1]) if sample_number is not None
               else np.linspace(0, sample_count - 1, min(sample_count, max_samples), dtype=int))
    displayed_live = live[displayed]
    amplitudes = _read_samples(folder, volume, ordinals[displayed], displayed_live, indices)
    axis_start, step = volume["sample_start"], volume["sample_step"]
    axis_end = axis_start + (sample_count - 1) * step
    rows = []
    for index, section_index in enumerate(displayed):
        ordinal = ordinals[section_index]
        row = traces[ordinal] if ordinal >= 0 else None
        summary = _statistics(amplitudes[index]) if displayed_live[index] else None
        rows.append({
            "position_number": int(section_index) + 1,
            "trace_number": int(ordinal) + 1 if row is not None else None,
            "inline": number if mode == "inline" else (
                volume["inlines"][section_index] if mode == "crossline" else
                int(row["inline"]) if row is not None and volume["kind"] == "3d" else None),
            "crossline": number if mode == "crossline" else (
                volume["crosslines"][section_index] if mode == "inline" else
                int(row["crossline"]) if row is not None and volume["kind"] == "3d" else None),
            "cdp": int(row["crossline"]) if row is not None and volume.get("navigation_line") else None,
            "distance_m": float(distances[section_index]) if np.isfinite(distances[section_index]) else None,
            "status": "live" if displayed_live[index] else "non_live" if row is not None else "missing",
            "amplitude_summary": summary,
        })

    known_distances = distances[np.isfinite(distances)]
    section = Section(ordinals, positions, live, distances, axis_start, axis_end)
    result = {
        "position_count": len(ordinals), "live_trace_count": int(live.sum()),
        "missing_trace_count": int((~existing).sum()), "non_live_trace_count": int((existing & ~live).sum()),
        "position_with_coordinates_count": int(np.isfinite(positions).all(axis=1).sum()),
        "section_distance_m": float(known_distances[-1]) if len(known_distances) else None,
        "transect_coordinate_operation": operation,
        "sample_axis": {"count": sample_count, "start": axis_start, "end": axis_end, "step": step},
        "sampling": {
            "strategy": "evenly_spaced_positions_and_samples" if sample_number is None else "exact_sample_number",
            "positions_read": len(displayed), "live_traces_read": int(displayed_live.sum()),
            "samples_per_live_trace": len(indices), "sample_number": sample_number,
            "first_sample_value": axis_start + int(indices[0]) * step,
            "last_sample_value": axis_start + int(indices[-1]) * step,
            "decimated": len(displayed) < len(ordinals) or len(indices) < sample_count,
        },
        "amplitude_summary": _statistics(amplitudes[displayed_live]), "trace_summaries": rows,
    }
    return result, section
