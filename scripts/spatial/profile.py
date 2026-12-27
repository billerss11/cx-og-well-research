"""Ellipsoidal chainage and native-cell samples along unconnected line parts."""

from __future__ import annotations

import math
from bisect import bisect_right
from typing import Any

from pyproj import Geod

from .terrain import Bathymetry

_GEOD = Geod(ellps="WGS84")
MAX_PROFILE_SAMPLES = 10_000
Point = tuple[float, float]


def _measure(line: list[Point]) -> tuple[list[float], list[float]]:
    """Measure each leg on WGS84, keeping zero-length vertices in the original path."""
    chainage = [0.0]
    bearings = []
    for start, end in zip(line, line[1:]):
        azimuth, _, distance = _GEOD.inv(*start, *end)
        if not math.isfinite(distance):
            raise ValueError("Invalid path coordinates")
        chainage.append(chainage[-1] + distance)
        bearings.append(azimuth)
    return chainage, bearings


def _point_at(
    line: list[Point], chainage: list[float], bearings: list[float], distance: float
) -> Point:
    """Locate a regular sample on the original path, preserving exact vertices."""
    index = bisect_right(chainage, distance) - 1
    if chainage[index] == distance:
        return line[index]
    lon, lat, _ = _GEOD.fwd(*line[index], bearings[index], distance - chainage[index])
    return lon, lat


def seabed_profile(
    terrain: Bathymetry,
    lines: list[list[Point]],
    spacing_m: float,
    source: str,
    *,
    include_vertices: bool,
) -> dict[str, Any]:
    """Use regular samples plus the end of each part. Also sample user-drawn bends."""
    if not math.isfinite(spacing_m) or spacing_m <= 0:
        raise ValueError("Spacing must be positive")
    parts = []
    positions = []
    records = []
    total = 0.0
    for line in lines:
        distances, bearings = _measure(line)
        length = distances[-1]
        if length == 0:
            continue
        count = math.ceil(length / spacing_m)
        if count + 1 + len(positions) > MAX_PROFILE_SAMPLES:
            raise ValueError(f"Use a longer sample interval (limit {MAX_PROFILE_SAMPLES} samples)")
        # A geodesic round trip can miss a nominal station by nanometers.
        # Preserve the exact vertex once, without a near-zero slope interval.
        offsets = {round(i * spacing_m, 6): i * spacing_m for i in range(count)}
        for distance in distances if include_vertices else [length]:
            offsets[round(distance, 6)] = distance
        if len(offsets) + len(positions) > MAX_PROFILE_SAMPLES:
            raise ValueError(f"Use a longer sample interval (limit {MAX_PROFILE_SAMPLES} samples)")
        for offset in sorted(offsets.values()):
            positions.append(_point_at(line, distances, bearings, offset))
            records.append({"distance_m": total + offset, "part": len(parts)})
        parts.append({
            "distances_m": [total + d for d in distances],
        })
        total += length
    if not positions:
        raise ValueError("Choose at least two distinct points")

    samples = terrain.sample(positions, source, slope=False)
    previous = None
    for record, sample in zip(records, samples, strict=True):
        record.update(sample)
        record["grade_deg"] = None
        if (
            previous is not None
            and previous["part"] == record["part"]
            and record["source"] is not None
            and previous["source"] == record["source"]
            and record["elevation_m"] is not None
            and previous["elevation_m"] is not None
        ):
            run = record["distance_m"] - previous["distance_m"]
            rise = record["elevation_m"] - previous["elevation_m"]
            if run > 0:
                record["grade_deg"] = math.degrees(math.atan2(rise, run))
        previous = record
    return {
        "distance_m": total,
        "spacing_m": spacing_m,
        "parts": parts,
        "samples": records,
    }


def summarize_profile(samples, *, elevation_field="elevation_m"):
    """Describe the sampled highs, grades, gaps and source changes shown on profiles."""
    def valid(sample):
        return (sample is not None and sample["source"] is not None
                and sample[elevation_field] is not None and math.isfinite(sample[elevation_field]))

    summaries = {}
    breaks, gaps = [], []
    previous = previous_source = None
    valid_count = 0
    for index, sample in enumerate(samples):
        part, distance, source = sample["part"], sample["distance_m"], sample["source"]
        same_part = previous is not None and previous["part"] == part
        if previous is not None and not same_part:
            breaks.append({"sample_index": index, "kind": "part_break", "part": part, "distance_m": distance})
            previous_source = None
        if not valid(sample):
            next_sample = samples[index + 1] if index + 1 < len(samples) else None
            start = (previous["distance_m"] + distance) / 2 if same_part else distance
            end = (next_sample["distance_m"] + distance) / 2 if next_sample and next_sample["part"] == part else distance
            if gaps and gaps[-1]["end_distance_m"] == start and same_part and not valid(previous):
                gaps[-1]["end_distance_m"] = end
            else:
                gaps.append({"part": part, "start_distance_m": start, "end_distance_m": end})
            previous = sample
            continue

        if previous_source is not None and previous_source != source:
            breaks.append({"sample_index": index, "kind": "source_seam", "part": part,
                           "distance_m": distance, "from_source": previous_source, "to_source": source})
        previous_source = source
        valid_count += 1
        key = part, source
        high = {"sample_index": index, "distance_m": distance, "elevation_m": sample[elevation_field]}
        summary = summaries.setdefault(key, {"part": part, "source": source, "high": high, "steepest": None})
        if high["elevation_m"] > summary["high"]["elevation_m"]:
            summary["high"] = high
        steepest = summary["steepest"]
        grade = sample["grade_deg"]
        if same_part and valid(previous) and previous["source"] == source and grade is not None and (
            steepest is None or abs(grade) > abs(steepest["grade_deg"])
        ):
            summary["steepest"] = {
                "start_sample_index": index - 1, "end_sample_index": index,
                "start_distance_m": previous["distance_m"], "end_distance_m": distance, "grade_deg": grade,
            }
        previous = sample
    return {"valid_sample_count": valid_count, "by_part_source": list(summaries.values()),
            "breaks": breaks, "gaps": gaps}
