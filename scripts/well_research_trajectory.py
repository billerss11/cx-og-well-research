"""Trajectory and dogleg severity helpers."""

from __future__ import annotations

import math
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from well_research_config import *
from well_research_core import *

_WGS84_COLUMNS = ("Longitude_WGS84", "Latitude_WGS84")
_SOURCE_COLUMNS = ("Longitude", "Latitude")
_RAW_COORDINATE_NOTE = "Published WGS84 station coordinates are unavailable. Latitude and longitude use the original source datum."


def _minimum_curvature_step(delta_md, inclination_1_deg, azimuth_1_deg, inclination_2_deg, azimuth_2_deg):
    """Return east, north and vertical increments in feet, then dogleg severity in degrees/100 ft."""
    inc1, inc2 = math.radians(inclination_1_deg), math.radians(inclination_2_deg)
    az1, az2 = math.radians(azimuth_1_deg), math.radians(azimuth_2_deg)
    cos_dogleg = math.cos(inc1) * math.cos(inc2) + math.sin(inc1) * math.sin(inc2) * math.cos(az2 - az1)
    dogleg = math.acos(max(-1.0, min(1.0, cos_dogleg)))
    ratio = 1.0 if abs(dogleg) < 1e-12 else 2.0 / dogleg * math.tan(dogleg / 2.0)
    east = delta_md / 2 * (math.sin(inc1) * math.sin(az1) + math.sin(inc2) * math.sin(az2)) * ratio
    north = delta_md / 2 * (math.sin(inc1) * math.cos(az1) + math.sin(inc2) * math.cos(az2)) * ratio
    vertical = delta_md / 2 * (math.cos(inc1) + math.cos(inc2)) * ratio
    return east, north, vertical, math.degrees(dogleg) * 100.0 / delta_md


def dls_analysis(azimuth: pd.DataFrame, min_step: float, limit: int) -> dict[str, Any]:
    if not 0 < min_step < float("inf"):
        raise ValueError("Minimum MD spacing must be a positive finite value")
    if azimuth.empty or not {"MD", "Deviation Angle", "Azimuth"}.issubset(azimuth.columns):
        return {"records": int(len(azimuth)), "available": False, "units": AZIMUTH_DLS_UNITS}

    df = azimuth.copy()
    for col in ["MD", "Deviation Angle", "Azimuth"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["MD", "Deviation Angle", "Azimuth"]).sort_values("MD", kind="stable", ignore_index=True)
    if df.empty:
        return {"records": 0, "available": False, "units": AZIMUTH_DLS_UNITS}
    df["MD_Diff"] = df["MD"].diff()
    df["Is_MD_Problematic"] = (df["MD_Diff"] < min_step) & (df["MD_Diff"] > 0)

    selected = []
    last_md = None
    for idx, row in df.iterrows():
        md = row["MD"]
        if last_md is None or (md > last_md and (md - last_md >= min_step or idx == df.index[-1])):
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
        dx, dy, dz, dls = _minimum_curvature_step(
            delta_md, prev["Deviation Angle"], prev["Azimuth"], cur["Deviation Angle"], cur["Azimuth"],
        )
        east.append(east[-1] + dx)
        north.append(north[-1] + dy)
        tvd.append(tvd[-1] + dz)
        dls_values.append(dls)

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


def _wgs84_offsets_ft(longitude, latitude):
    """Ground offsets from the first published station, in feet."""
    from pyproj import Geod

    lon = np.asarray(longitude, dtype=float)
    lat = np.asarray(latitude, dtype=float)
    bearing, _, distance_m = Geod(ellps="WGS84").inv(
        [lon[0]] * len(lon), [lat[0]] * len(lat), lon, lat,
    )
    azimuth = np.radians(bearing)
    distance_ft = np.asarray(distance_m) / 0.3048
    return distance_ft * np.sin(azimuth), distance_ft * np.cos(azimuth)


def standard_wellpath_metrics(points: pd.DataFrame) -> dict[str, Any]:
    if points.empty or "Survey Point TVD" not in points.columns:
        return {}

    p = points.sort_values("Survey Point MD") if "Survey Point MD" in points.columns else points.copy()
    tvd_values = pd.to_numeric(p["Survey Point TVD"], errors="coerce")
    first_tvd = float(tvd_values.iloc[0])
    final_tvd = float(tvd_values.iloc[-1])
    tvd_delta = final_tvd - first_tvd

    dx = dy = None
    if set(_WGS84_COLUMNS).issubset(p.columns):
        endpoints = p.iloc[[0, -1]]
        east, north = _wgs84_offsets_ft(endpoints["Longitude_WGS84"], endpoints["Latitude_WGS84"])
        dx, dy = float(east[-1]), float(north[-1])
        basis = "wgs84_geodesic"
    elif {"Longitude", "Latitude"}.issubset(p.columns):
        east, north = lon_lat_to_local_offsets_ft(p["Longitude"], p["Latitude"])
        dx = float(east[-1] - east[0])
        dy = float(north[-1] - north[0])
        basis = "local_lon_lat_offsets"
    elif {"Calc_Easting_offset_ft", "Calc_Northing_offset_ft"}.issubset(p.columns):
        dx = float(p["Calc_Easting_offset_ft"].iloc[-1] - p["Calc_Easting_offset_ft"].iloc[0])
        dy = float(p["Calc_Northing_offset_ft"].iloc[-1] - p["Calc_Northing_offset_ft"].iloc[0])
        basis = "calculated_trajectory_offsets"
    if dx is None or dy is None or not (math.isfinite(dx) and math.isfinite(dy)):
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
    columns = dataset_columns(data_dir, "azimuth")
    has_wgs84 = set(_WGS84_COLUMNS).issubset(columns)
    longitude, latitude = _WGS84_COLUMNS if has_wgs84 else _SOURCE_COLUMNS
    rows = _trajectory_rows(
        f"""
        SELECT
            MD AS measured_depth_ft,
            TVD AS tvd_ft,
            "Deviation Angle" AS inclination_deg,
            Azimuth AS azimuth_deg,
            easting AS easting_ft,
            northing AS northing_ft,
            {latitude} AS latitude,
            {longitude} AS longitude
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
    result = {"metrics": metric_rows[0] if metric_rows else None, "rows": rows}
    if rows and not has_wgs84:
        result["warnings"] = [_RAW_COORDINATE_NOTE]
    return result


_SURVEY_AXES = ["MD", "TVD", "Longitude", "Latitude"]
_HEADER_FIELDS = ["REGION_CODE", "BH_TOTAL_MD", "WELL_BORE_TVD", "WELL_TD_SS", "RKB_ELEVATION"]
_AZIMUTH_DETAIL = {
    "MD": "measured_depth_ft", "TVD": "source_tvd_ft",
    "Deviation Angle": "inclination_deg", "Azimuth": "azimuth_deg",
    "easting": "source_easting_ft", "northing": "source_northing_ft",
    "Latitude": "latitude", "Longitude": "longitude",
}


def _survey_input(data_dir, api, key, api_column, columns, warnings):
    available = dataset_columns(data_dir, key)
    if not available or api_column not in available:
        reason = "file missing" if not available else f"missing {api_column}"
        warnings.append(f"{DATASETS[key]}: {reason}.")
        return None
    selected = [c for c in columns if c in available]
    path = sql_literal(parquet_path(data_dir, key).as_posix())
    frame = duckdb_df(
        f"SELECT {columns_sql(selected or [api_column])} FROM read_parquet({path}, file_row_number=true) "
        f'WHERE "{api_column}" = ? ORDER BY file_row_number', [api],
    ).reindex(columns=selected)
    for column in frame.columns.difference(["REGION_CODE"]):
        frame[column] = pd.to_numeric(frame[column], errors="coerce").astype(float)
    return frame.replace([np.inf, -np.inf], np.nan)


def _survey_check(az, points, headers, warnings):
    can_compare = az is not None and points is not None
    for name, frame in (("azimuth", az), ("points", points)):
        if frame is not None:
            missing = [column for column in _SURVEY_AXES if column not in frame]
            if missing:
                warnings.append(f"{DATASETS[name]} lacks {', '.join(missing)}.")
                can_compare = False
    header = {}
    if headers is not None:
        if len(headers) == 1:
            header = headers.iloc[0].to_dict()
            missing = [field for field in _HEADER_FIELDS if field not in header]
            if missing:
                warnings.append(f"df_boreholes.parquet lacks {', '.join(missing)}.")
            elif pd.isna(header["REGION_CODE"]) or header["REGION_CODE"] != "G":
                warnings.append("Gulf screening requires a borehole header with REGION_CODE G.")
        else:
            warnings.append(f"Expected one borehole header for this API, found {len(headers)}.")
    n_az = len(az) if az is not None else None
    n_pts = len(points) if points is not None else None
    az_end = az.iloc[-1] if n_az else {}
    pt_end = {}
    if n_pts and "MD" in points and points["MD"].notna().any():
        pt_end = points.loc[points["MD"].idxmax()]

    def delta(end, reported):
        if pd.isna(end) or pd.isna(reported):
            return None
        return float(Decimal(str(end)) - Decimal(str(reported)))

    total_md, total_tvd = header.get("BH_TOTAL_MD"), header.get("WELL_BORE_TVD")
    rkb, subsea = header.get("RKB_ELEVATION"), header.get("WELL_TD_SS")
    md_delta = delta(az_end.get("MD"), total_md)
    tvd_delta = delta(az_end.get("TVD"), total_tvd)
    pt_tvd_delta = delta(pt_end.get("TVD"), total_tvd)
    max_diffs = {}
    mismatch_count = None
    if can_compare:
        # Published row order matters. Joining on rounded MD hides duplicates and reordering.
        pair_diffs = (az[_SURVEY_AXES] - points[_SURVEY_AXES]).abs()
        max_diffs = pair_diffs.max().to_dict()
        matched = pair_diffs.le([0.50000001, 0.50000001, 0.00000051, 0.00000051]).all(axis=1)
        for frame in (az, points):
            matched &= frame["Longitude"].between(-180, 180) & frame["Latitude"].between(-90, 90)
        mismatch_count = int((~matched).sum())

    level = "relative"
    if warnings:
        status = "unavailable"
    elif n_az == 0:
        status = "no_survey"
    elif n_az == 1:
        status = "single_station"
    elif (any(pd.isna(v) for v in (rkb, total_md, total_tvd, subsea))
          or min(rkb, total_tvd, subsea) <= 0 or total_tvd - subsea != rkb):
        status = "header"
    elif mismatch_count or n_az != points["MD"].nunique():
        status = "station_mismatch"
    else:
        md, tvd = az["MD"], az["TVD"]
        steps = md.diff().iloc[1:]
        path_ok = ((md >= 0) & (tvd >= -0.005) & (tvd <= md + 0.01)).all()
        increments_ok = ((steps > 0) & (tvd.diff().iloc[1:].abs() <= steps + 0.02)).all()
        if not (path_ok and increments_ok):
            status = "invalid_path"
        elif abs(md_delta) <= 0.5 and abs(tvd_delta) <= 0.5 and pt_tvd_delta == 0:
            status, level = "screened", "strict"
        else:
            status = "end_depth"
            if abs(md_delta) <= 0.5 and abs(tvd_delta) <= 10:
                level = "estimated"

    return to_jsonable({
        "status": status, "display_level": level, "warnings": warnings,
        "azimuth_station_count": n_az, "points_station_count": n_pts,
        "points_distinct_md_count": points["MD"].nunique() if points is not None and "MD" in points else None,
        "mismatched_station_count": mismatch_count,
        "max_paired_md_difference_ft": max_diffs.get("MD"),
        "max_paired_tvd_difference_ft": max_diffs.get("TVD"),
        "max_paired_longitude_difference_deg": max_diffs.get("Longitude"),
        "max_paired_latitude_difference_deg": max_diffs.get("Latitude"),
        "azimuth_end_md_ft": az_end.get("MD"), "azimuth_end_tvd_ft": az_end.get("TVD"),
        "points_end_md_ft": pt_end.get("MD"), "points_end_tvd_ft": pt_end.get("TVD"),
        "header_total_md_ft": total_md, "header_tvd_ft": total_tvd,
        "header_subsea_td_ft": subsea, "header_rkb_elevation_ft": rkb,
        "end_md_delta_ft": md_delta, "end_tvd_delta_ft": tvd_delta,
        "points_end_md_delta_ft": delta(pt_end.get("MD"), total_md),
        "points_end_tvd_delta_ft": pt_tvd_delta,
        "datum_note": "Points and borehole depths reference the rig Kelly bushing. "
                      "BSEE does not specify the Azimuth TVD datum. Agreement supports an inferred "
                      "common reference. This numerical screen cannot certify a vertical datum.",
    })


def well_trajectory_analysis(
    data_dir: Path,
    api_well_number: str,
    minimum_md_spacing_ft: float = DEFAULT_MD_SPACING_FT,
) -> dict[str, Any]:
    warnings = []
    az = _survey_input(
        data_dir, api_well_number, "azimuth", "API Number", [*_AZIMUTH_DETAIL, *_WGS84_COLUMNS], warnings,
    )
    try:
        points = _survey_input(
            data_dir, api_well_number, "points", "API Number",
            ["Survey Point MD", "Survey Point TVD", "Longitude", "Latitude"], warnings,
        )
    except (duckdb.Error, OSError):
        points = None
        warnings.append("Cannot read df_points.parquet. The station comparison is unavailable.")
    if points is not None:
        points = points.rename(columns={"Survey Point MD": "MD", "Survey Point TVD": "TVD"})
    headers = _survey_input(
        data_dir, api_well_number, "boreholes", "API_WELL_NUMBER",
        _HEADER_FIELDS, warnings,
    )
    survey_check = _survey_check(az, points, headers, warnings)
    source_rows = []
    analysis_warnings = []
    has_wgs84 = az is not None and set(_WGS84_COLUMNS).issubset(az.columns)
    if az is not None:
        missing = [name for name in ("Deviation Angle", "Azimuth") if name not in az]
        if missing:
            analysis_warnings.append(
                f"df_azimuth.parquet lacks {', '.join(missing)}. Trajectory diagnostics are incomplete."
            )
        if has_wgs84:
            az = az.assign(Longitude=az["Longitude_WGS84"], Latitude=az["Latitude_WGS84"])
        elif not az.empty:
            analysis_warnings.append(f"{_RAW_COORDINATE_NOTE} Ground offsets and position differences are unavailable.")
        az = az.reindex(columns=_AZIMUTH_DETAIL)
        valid = az.dropna(subset=["MD", "Deviation Angle", "Azimuth"]).sort_values("MD", kind="stable")
        source_rows = to_jsonable(valid.rename(columns=_AZIMUTH_DETAIL).to_dict("records"))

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
    if has_wgs84 and analyzed_rows:
        source_east, source_north = _wgs84_offsets_ft(
            [row["longitude"] for row in analyzed_rows],
            [row["latitude"] for row in analyzed_rows],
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
                dx, dy, dz, dls = _minimum_curvature_step(
                    delta_md, previous["inclination_deg"], previous["azimuth_deg"],
                    source_row["inclination_deg"], source_row["azimuth_deg"],
                )
                calculated_easting += dx
                calculated_northing += dy
                calculated_tvd += dz

        relative_source_easting = relative_source_northing = None
        if has_wgs84 and math.isfinite(source_east[index]) and math.isfinite(source_north[index]):
            relative_source_easting = float(source_east[index])
            relative_source_northing = float(source_north[index])
        source_departure = (math.hypot(relative_source_easting, relative_source_northing)
                            if relative_source_easting is not None else None)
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
                "source_departure_ft": source_departure,
                "calculated_departure_ft": math.hypot(calculated_easting, calculated_northing),
            }
        )

    source_departures = [r["source_departure_ft"] for r in result_rows if r["source_departure_ft"] is not None]
    calculated_departures = [r["calculated_departure_ft"] for r in result_rows]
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
    if has_wgs84 and len(position_deltas) < len(result_rows):
        analysis_warnings.append("Missing or invalid WGS84 station coordinates limit ground offsets and position differences.")
    return {
        "minimum_md_spacing_ft": minimum_md_spacing_ft,
        "survey_check": survey_check,
        "warnings": analysis_warnings,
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
