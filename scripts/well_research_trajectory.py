"""Trajectory and dogleg severity helpers."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from well_research_config import *
from well_research_core import *


def dls_analysis(azimuth: pd.DataFrame, min_step: float, limit: int) -> dict[str, Any]:
    if azimuth.empty or not {"MD", "Deviation Angle", "Azimuth"}.issubset(azimuth.columns):
        return {"records": int(len(azimuth)), "available": False, "units": AZIMUTH_DLS_UNITS}

    df = azimuth.sort_values("MD").copy()
    for col in ["MD", "Deviation Angle", "Azimuth"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["MD", "Deviation Angle", "Azimuth"])
    df["MD_Diff"] = df["MD"].diff()
    df["Is_MD_Problematic"] = (df["MD_Diff"] < min_step) & (df["MD_Diff"] > 0)

    selected = []
    last_md = None
    for idx, row in df.iterrows():
        md = row["MD"]
        if last_md is None or md - last_md >= min_step or idx == df.index[-1]:
            selected.append(idx)
            last_md = md
    used = df.loc[selected].copy()

    dls_values = [np.nan]
    tvd = [0.0]
    north = [0.0]
    east = [0.0]
    for i in range(1, len(used)):
        prev = used.iloc[i - 1]
        cur = used.iloc[i]
        delta_md = float(cur["MD"] - prev["MD"])
        inc1 = math.radians(float(prev["Deviation Angle"]))
        inc2 = math.radians(float(cur["Deviation Angle"]))
        azi1 = math.radians(float(prev["Azimuth"] % 360))
        azi2 = math.radians(float(cur["Azimuth"] % 360))
        cos_dl = math.cos(inc2 - inc1) - math.sin(inc1) * math.sin(inc2) * (1 - math.cos(azi2 - azi1))
        cos_dl = max(-1.0, min(1.0, cos_dl))
        dogleg = math.acos(cos_dl)
        dls_values.append(math.degrees(dogleg) * 100 / delta_md if delta_md else np.nan)
        rf = 1.0 if abs(dogleg) < 1e-12 else 2 / dogleg * math.tan(dogleg / 2)
        north.append(
            north[-1] + delta_md / 2 * (math.sin(inc1) * math.cos(azi1) + math.sin(inc2) * math.cos(azi2)) * rf
        )
        east.append(east[-1] + delta_md / 2 * (math.sin(inc1) * math.sin(azi1) + math.sin(inc2) * math.sin(azi2)) * rf)
        tvd.append(tvd[-1] + delta_md / 2 * (math.cos(inc1) + math.cos(inc2)) * rf)

    used["DLS"] = dls_values
    used["Calc_TVD_ft"] = tvd
    used["Calc_Northing_offset_ft"] = north
    used["Calc_Easting_offset_ft"] = east
    dls_series = pd.to_numeric(used["DLS"], errors="coerce").dropna()
    horizontal = float(math.hypot(east[-1], north[-1])) if east and north else None
    final_tvd = float(tvd[-1]) if tvd else None

    return {
        "records": int(len(df)),
        "available": True,
        "units": AZIMUTH_DLS_UNITS,
        "used_points": int(len(used)),
        "excluded_points": int(len(df) - len(used)),
        "md_spacing_lt_min_step": int(df["Is_MD_Problematic"].sum()),
        "min_step_ft": min_step,
        "max_deviation_deg": float(df["Deviation Angle"].max()) if len(df) else None,
        "max_dls_deg_per_100ft": float(dls_series.max()) if not dls_series.empty else None,
        "avg_dls_deg_per_100ft": float(dls_series.mean()) if not dls_series.empty else None,
        "calculated_horizontal_distance_ft": horizontal,
        "calculated_final_tvd_ft": final_tvd,
        "calculated_horizontal_tvd_ratio": horizontal / final_tvd if horizontal is not None and final_tvd else None,
        "sample": top_rows(
            used,
            [
                "MD",
                "Deviation Angle",
                "Azimuth",
                "DLS",
                "Calc_TVD_ft",
                "Calc_Easting_offset_ft",
                "Calc_Northing_offset_ft",
            ],
            limit,
        ),
    }


def lon_lat_to_local_offsets_ft(longitude: pd.Series, latitude: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    lon = pd.to_numeric(longitude, errors="coerce").to_numpy(dtype=float)
    lat = pd.to_numeric(latitude, errors="coerce").to_numpy(dtype=float)
    if len(lon) == 0:
        return lon, lat

    origin_lat_rad = math.radians(float(lat[0]))
    east = (lon - lon[0]) * math.pi / 180.0 * EARTH_RADIUS_FT * math.cos(origin_lat_rad)
    north = (lat - lat[0]) * math.pi / 180.0 * EARTH_RADIUS_FT
    return east, north


def standard_wellpath_metrics(points: pd.DataFrame) -> dict[str, Any]:
    if points.empty or "Survey Point TVD" not in points.columns:
        return {}

    p = points.sort_values("Survey Point MD") if "Survey Point MD" in points.columns else points.copy()
    tvd_values = pd.to_numeric(p["Survey Point TVD"], errors="coerce")
    first_tvd = float(tvd_values.iloc[0])
    final_tvd = float(tvd_values.iloc[-1])
    tvd_delta = final_tvd - first_tvd

    if {"Longitude", "Latitude"}.issubset(p.columns):
        east, north = lon_lat_to_local_offsets_ft(p["Longitude"], p["Latitude"])
        dx = float(east[-1] - east[0])
        dy = float(north[-1] - north[0])
        basis = "local_lon_lat_offsets"
    elif {"Calc_Easting_offset_ft", "Calc_Northing_offset_ft"}.issubset(p.columns):
        dx = float(p["Calc_Easting_offset_ft"].iloc[-1] - p["Calc_Easting_offset_ft"].iloc[0])
        dy = float(p["Calc_Northing_offset_ft"].iloc[-1] - p["Calc_Northing_offset_ft"].iloc[0])
        basis = "calculated_trajectory_offsets"
    elif {"easting", "northing"}.issubset(p.columns):
        dx = float(p["easting"].iloc[-1] - p["easting"].iloc[0])
        dy = float(p["northing"].iloc[-1] - p["northing"].iloc[0])
        basis = "webmerc_legacy_fallback"
    else:
        return {
            "first_tvd_ft": first_tvd,
            "final_tvd_ft": final_tvd,
            "tvd_delta_ft": tvd_delta,
            "coordinate_basis": "unavailable",
        }

    horiz = float(math.hypot(dx, dy))
    return {
        "horizontal_distance_ft": horiz,
        "first_tvd_ft": first_tvd,
        "final_tvd_ft": final_tvd,
        "tvd_delta_ft": tvd_delta,
        "horizontal_tvd_ratio": horiz / tvd_delta if tvd_delta else None,
        "delta_easting_ft": dx,
        "delta_northing_ft": dy,
        "coordinate_basis": basis,
    }


def _trajectory_dataset(data_dir: Path, filename: str) -> str:
    path = data_dir / filename
    if not path.is_file():
        raise FileNotFoundError(f"Missing trajectory dataset: {filename}")
    return path.as_posix().replace("'", "''")


def _trajectory_rows(sql: str, parameters: list[Any]) -> list[dict[str, Any]]:
    return to_jsonable(duckdb_df(sql, parameters).to_dict(orient="records"))


def well_trajectory(data_dir: Path, api_well_number: str) -> dict[str, Any]:
    trajectory = _trajectory_dataset(data_dir, "df_azimuth.parquet")
    metrics = _trajectory_dataset(data_dir, "df_wellpath_metrics.parquet")
    rows = _trajectory_rows(
        f"""
        SELECT
            MD AS measured_depth_ft,
            TVD AS tvd_ft,
            "Deviation Angle" AS inclination_deg,
            Azimuth AS azimuth_deg,
            easting AS easting_ft,
            northing AS northing_ft,
            Latitude AS latitude,
            Longitude AS longitude
        FROM read_parquet('{trajectory}')
        WHERE "API Number" = ?
        ORDER BY MD
        """,
        [api_well_number],
    )
    metric_rows = _trajectory_rows(
        f"""
        SELECT
            calc_trajectory_type AS trajectory_type,
            calc_max_inclination_deg AS max_inclination_deg,
            calc_max_horizontal_departure_ft AS max_departure_ft,
            calc_max_dls_deg_per_100ft AS max_dls_deg_per_100ft,
            metric_status,
            metric_version
        FROM read_parquet('{metrics}')
        WHERE "API Number" = ?
        LIMIT 1
        """,
        [api_well_number],
    )
    return {"metrics": metric_rows[0] if metric_rows else None, "rows": rows}


def well_trajectory_analysis(
    data_dir: Path,
    api_well_number: str,
    minimum_md_spacing_ft: float = 100.0,
) -> dict[str, Any]:
    trajectory = _trajectory_dataset(data_dir, "df_azimuth.parquet")
    source_rows = _trajectory_rows(
        f"""
        SELECT
            MD AS measured_depth_ft,
            TVD AS source_tvd_ft,
            "Deviation Angle" AS inclination_deg,
            Azimuth AS azimuth_deg,
            easting AS source_easting_ft,
            northing AS source_northing_ft,
            Latitude AS latitude,
            Longitude AS longitude
        FROM read_parquet('{trajectory}')
        WHERE "API Number" = ?
          AND MD IS NOT NULL
          AND "Deviation Angle" IS NOT NULL
          AND Azimuth IS NOT NULL
        ORDER BY MD
        """,
        [api_well_number],
    )

    analyzed_rows: list[dict[str, Any]] = []
    for row in source_rows:
        if not analyzed_rows:
            analyzed_rows.append(row)
            continue
        previous_md = analyzed_rows[-1]["measured_depth_ft"]
        current_md = row["measured_depth_ft"]
        if current_md - previous_md >= minimum_md_spacing_ft:
            analyzed_rows.append(row)
    if source_rows and analyzed_rows[-1] is not source_rows[-1]:
        if source_rows[-1]["measured_depth_ft"] > analyzed_rows[-1][
            "measured_depth_ft"
        ]:
            analyzed_rows.append(source_rows[-1])

    result_rows: list[dict[str, Any]] = []
    calculated_easting = 0.0
    calculated_northing = 0.0
    calculated_tvd = 0.0
    source_origin_easting = (
        analyzed_rows[0].get("source_easting_ft")
        if analyzed_rows
        else None
    )
    source_origin_northing = (
        analyzed_rows[0].get("source_northing_ft")
        if analyzed_rows
        else None
    )

    for index, source_row in enumerate(analyzed_rows):
        dls = None
        if index:
            previous = analyzed_rows[index - 1]
            delta_md = (
                source_row["measured_depth_ft"]
                - previous["measured_depth_ft"]
            )
            if delta_md > 0:
                inclination_1 = math.radians(previous["inclination_deg"])
                inclination_2 = math.radians(
                    source_row["inclination_deg"]
                )
                azimuth_1 = math.radians(previous["azimuth_deg"])
                azimuth_2 = math.radians(source_row["azimuth_deg"])
                cosine_dogleg = (
                    math.cos(inclination_1) * math.cos(inclination_2)
                    + math.sin(inclination_1)
                    * math.sin(inclination_2)
                    * math.cos(azimuth_2 - azimuth_1)
                )
                dogleg = math.acos(
                    max(-1.0, min(1.0, cosine_dogleg))
                )
                ratio_factor = (
                    1.0
                    if abs(dogleg) < 1e-12
                    else 2.0 / dogleg * math.tan(dogleg / 2.0)
                )
                calculated_northing += (
                    delta_md
                    / 2.0
                    * (
                        math.sin(inclination_1) * math.cos(azimuth_1)
                        + math.sin(inclination_2)
                        * math.cos(azimuth_2)
                    )
                    * ratio_factor
                )
                calculated_easting += (
                    delta_md
                    / 2.0
                    * (
                        math.sin(inclination_1) * math.sin(azimuth_1)
                        + math.sin(inclination_2)
                        * math.sin(azimuth_2)
                    )
                    * ratio_factor
                )
                calculated_tvd += (
                    delta_md
                    / 2.0
                    * (
                        math.cos(inclination_1)
                        + math.cos(inclination_2)
                    )
                    * ratio_factor
                )
                dls = math.degrees(dogleg) * 100.0 / delta_md

        source_easting = source_row.get("source_easting_ft")
        source_northing = source_row.get("source_northing_ft")
        relative_source_easting = (
            source_easting - source_origin_easting
            if source_easting is not None
            and source_origin_easting is not None
            else None
        )
        relative_source_northing = (
            source_northing - source_origin_northing
            if source_northing is not None
            and source_origin_northing is not None
            else None
        )
        position_delta = (
            math.hypot(
                calculated_easting - relative_source_easting,
                calculated_northing - relative_source_northing,
            )
            if relative_source_easting is not None
            and relative_source_northing is not None
            else None
        )
        result_rows.append(
            {
                **source_row,
                "source_relative_easting_ft": relative_source_easting,
                "source_relative_northing_ft": relative_source_northing,
                "calculated_tvd_ft": calculated_tvd,
                "calculated_easting_ft": calculated_easting,
                "calculated_northing_ft": calculated_northing,
                "dls_deg_per_100ft": dls,
                "position_delta_ft": position_delta,
            }
        )

    source_departures = [
        math.hypot(
            row["source_relative_easting_ft"],
            row["source_relative_northing_ft"],
        )
        for row in result_rows
        if row["source_relative_easting_ft"] is not None
        and row["source_relative_northing_ft"] is not None
    ]
    calculated_departures = [
        math.hypot(
            row["calculated_easting_ft"],
            row["calculated_northing_ft"],
        )
        for row in result_rows
    ]
    dls_values = [
        row["dls_deg_per_100ft"]
        for row in result_rows
        if row["dls_deg_per_100ft"] is not None
    ]
    position_deltas = [
        row["position_delta_ft"]
        for row in result_rows
        if row["position_delta_ft"] is not None
    ]
    return {
        "minimum_md_spacing_ft": minimum_md_spacing_ft,
        "summary": {
            "source_station_count": len(source_rows),
            "analyzed_station_count": len(result_rows),
            "source_max_departure_ft": (
                max(source_departures) if source_departures else None
            ),
            "calculated_max_departure_ft": (
                max(calculated_departures)
                if calculated_departures
                else None
            ),
            "max_position_delta_ft": (
                max(position_deltas) if position_deltas else None
            ),
            "max_dls_deg_per_100ft": (
                max(dls_values) if dls_values else None
            ),
        },
        "rows": result_rows,
    }
