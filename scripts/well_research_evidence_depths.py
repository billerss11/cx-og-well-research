"""Tie reported wellbore evidence depths to the published numerical survey."""

from __future__ import annotations

import math

import numpy as np

from well_research_core import dataset_columns, duckdb_df, parquet_sql
from well_research_depth import exact_api
from well_research_well_context import well_wellbore


SAMPLING_INTERVAL_FT = 20.0
DATASETS = [
    "azimuth", "eor_main", "eor_geomarkers", "bhp", "eor_completions",
    "eor_perf", "war_main", "open_hole_runs",
]
EVIDENCE_FIELDS = {
    "geological_markers": (("top_md_ft",), ("eor_id", "marker_name")),
    "bhp_surveys": (("measured_depth_ft",), ("test_date", "completion_name", "reservoir_name")),
    "perforations": (("perforation_top_md_ft", "perforation_base_md_ft"), ("eor_id", "completion_id")),
    "open_hole_runs": (("interval_top_md_ft", "interval_bottom_md_ft"), ("report_id", "open_hole_id")),
}
UNITS = {
    "measured_depth_ft": "ft", "tvd_ft": "ft", "easting_offset_ft": "ft",
    "northing_offset_ft": "ft", "inclination_deg": "deg", "azimuth_deg": "deg",
}


def register(well_commands):
    parser = well_commands.add_parser(
        "evidence-depths", help="Interpolate the released survey at reported evidence depths.",
    )
    parser.add_argument("api_well_number", type=exact_api)


def _survey(data_dir, api):
    columns = set(dataset_columns(data_dir, "azimuth"))
    if not {"API Number", "MD", "Deviation Angle", "Azimuth"} <= columns:
        return None
    tvd = 'TRY_CAST(TVD AS DOUBLE)' if "TVD" in columns else "NULL::DOUBLE"
    return duckdb_df(
        f"""
        SELECT TRY_CAST(MD AS DOUBLE) AS md, {tvd} AS tvd,
               TRY_CAST("Deviation Angle" AS DOUBLE) AS inc,
               TRY_CAST(Azimuth AS DOUBLE) AS azi
        FROM {parquet_sql(data_dir, 'azimuth')}
        WHERE "API Number" = ? AND MD IS NOT NULL
          AND "Deviation Angle" IS NOT NULL AND Azimuth IS NOT NULL
        ORDER BY md
        """,
        [api],
    )


def _finite_depth(value):
    try:
        depth = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return depth if math.isfinite(depth) else None


def _evidence_ties(evidence):
    return [
        {
            "group": group,
            "source_record": {name: row[name] for name in id_fields},
            "source_depth_field": field,
            "measured_depth_ft": depth,
        }
        for group, (depth_fields, id_fields) in EVIDENCE_FIELDS.items()
        for row in evidence[group] or []
        for field in depth_fields
        if (depth := _finite_depth(row[field])) is not None
    ]


def _interpolated_rows(stations, depths, origin_tvd):
    from wellpathpy import deviation

    md, inc, azi = stations[["md", "inc", "azi"]].to_numpy(dtype=float, copy=True).T
    if not np.isfinite([md, inc, azi]).all():
        raise ValueError("survey MD, inclination and azimuth must be finite")
    inc[inc >= 180] = 0
    azi[azi == 360] = 0
    resampled = deviation(md=md, inc=inc, azi=azi).minimum_curvature().resample(depths)
    if len(resampled.depth) != len(depths):
        raise ValueError("minimum curvature did not return every requested depth")
    if not np.isfinite([resampled.depth, resampled.easting, resampled.northing]).all():
        raise ValueError("minimum curvature returned nonfinite positions")
    angles = resampled.deviation()
    return [
        {
            "measured_depth_ft": depth,
            "tvd_ft": float(tvd),
            "easting_offset_ft": float(east),
            "northing_offset_ft": float(north),
            "inclination_deg": float(inclination),
            "azimuth_deg": float(azimuth),
        }
        for depth, tvd, east, north, inclination, azimuth in zip(
            depths, resampled.depth + origin_tvd, resampled.easting, resampled.northing,
            angles.inc, angles.azi,
        )
    ]


def run(args, data_dir, envelope):
    api = args.api_well_number
    evidence = well_wellbore(data_dir, api)
    stations = _survey(data_dir, api)
    ties = _evidence_ties(evidence)
    count = len(stations) if stations is not None else 0
    warnings = []
    result = {
        "status": "unavailable",
        "sampling_interval_ft": SAMPLING_INTERVAL_FT,
        "source_station_count": count,
        "first_md_ft": None,
        "last_md_ft": None,
        "tvd_reference": None,
        "outside_evidence_depth_count": 0,
        "evidence_group_counts": {group: evidence["group_counts"][group] for group in EVIDENCE_FIELDS},
        "evidence_ties": ties,
        "rows": [],
        "warnings": warnings,
    }
    if stations is None:
        warnings.append("The Azimuth dataset or its survey columns are unavailable.")
    elif count < 2:
        warnings.append("At least two directional survey stations are required.")
    elif not np.isfinite(stations["md"]).all():
        warnings.append("Survey measured depths must be finite.")
    else:
        first_md, last_md = float(stations["md"].iloc[0]), float(stations["md"].iloc[-1])
        result.update(first_md_ft=first_md, last_md_ft=last_md)
        if first_md > 0:
            warnings.append("The survey starts at a positive MD. Interpolation begins at that first station.")
        origin_tvd = _finite_depth(stations["tvd"].iloc[0])
        result["tvd_reference"] = "source_first_station" if origin_tvd is not None else "first_station_relative"
        if origin_tvd is None:
            warnings.append("First-station TVD is missing. TVD values are relative to that station.")
        in_range = [tie["measured_depth_ft"] for tie in ties if first_md <= tie["measured_depth_ft"] <= last_md]
        result["outside_evidence_depth_count"] = len(ties) - len(in_range)
        depths = {
            first_md + i * SAMPLING_INTERVAL_FT
            for i in range(int((last_md - first_md) // SAMPLING_INTERVAL_FT) + 1)
        }
        depths.update(in_range)
        depths.add(last_md)
        try:
            result["rows"] = _interpolated_rows(stations, sorted(depths), origin_tvd or 0.0)
        except (TypeError, ValueError) as error:
            warnings.append(f"Trajectory resampling failed. {error}")
        else:
            result["status"] = "ok"

    available_depths = {row["measured_depth_ft"] for row in result["rows"]}
    for tie in ties:
        depth = tie["measured_depth_ft"]
        if depth in available_depths:
            tie["status"] = "tied"
        elif result["first_md_ft"] is not None and not result["first_md_ft"] <= depth <= result["last_md_ft"]:
            tie["status"] = "outside_survey"
        else:
            tie["status"] = "survey_unavailable"

    return envelope(
        "well.evidence-depths", {"api_well_number": api}, result,
        data_dir=data_dir, datasets=DATASETS,
        source_family="BSEE directional surveys and reported wellbore evidence",
        join_identifier="API well number, source serial identifiers and measured depth",
        warnings=warnings, units=UNITS,
        derived_fields={
            "rows": "Minimum-curvature resampling in 20 ft MD steps and at exact in-range evidence depths.",
            "tvd_ft": "Minimum-curvature TVD from the first source station's TVD, or zero when absent.",
            "easting_offset_ft": "East displacement from the first source survey station.",
            "northing_offset_ft": "North displacement from the first source survey station.",
            "inclination_deg": "Approximate inclination derived from the resampled minimum-curvature positions.",
            "azimuth_deg": "Approximate azimuth derived from the resampled minimum-curvature positions.",
        },
    ), 0
