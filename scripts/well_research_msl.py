"""Screen BSEE survey records for nominal mean-sea-level display, not survey certification."""

from __future__ import annotations

import hashlib
import json
import math
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal, NamedTuple

import duckdb
import pandas as pd
from pyarrow import parquet

from well_research_core import ResearchDataError, parquet_path

COORDINATE_VERSION = "bsee-horizontal-v1-epsg15851"


class CoordinateDataError(ResearchDataError):
    """A map dataset needs to be regenerated from the original coordinates."""


@lru_cache(maxsize=16)
def _map_schema(path: Path, modified_ns: int, size: int) -> tuple[frozenset[str], str | None]:
    schema = parquet.read_schema(path)
    try:
        attrs = json.loads((schema.metadata or {}).get(b"PANDAS_ATTRS", b"{}"))
    except ValueError:
        attrs = {}
    version = attrs.get("coordinate_version") if isinstance(attrs, dict) else None
    return frozenset(key.upper() for key in schema.names), version


def check_map_coordinates(path: Path, *, require_bottom: bool = False) -> str:
    stat = path.stat()
    columns, version = _map_schema(path, stat.st_mtime_ns, stat.st_size)
    prefixes = ["SURF_"] if path.name == "df_boreholes.parquet" else [""]
    if require_bottom:
        prefixes.append("BOTM_")
    required = {
        f"{prefix}{axis}_WGS84"
        for prefix in prefixes
        for axis in ("LONGITUDE", "LATITUDE")
    }
    # Published WGS84 scalars can come from either desktop NAD27 operation.
    # Do not mix surveys from a different operation with the header.
    if path.name != "df_boreholes.parquet":
        header = path.with_name("df_boreholes.parquet")
        if header.is_file():
            info = header.stat()
            _, expected = _map_schema(header, info.st_mtime_ns, info.st_size)
            if expected != version:
                raise CoordinateDataError(f"{path.name} and boreholes have different coordinate versions.")
    if version not in {COORDINATE_VERSION, "bsee-horizontal-v1-epsg15856"} or not required <= columns:
        missing = required - columns
        scope = "map coordinates"
        if version == COORDINATE_VERSION and missing and all(name.startswith("BOTM_") for name in missing):
            scope = "bottom-hole map coordinates"
        raise CoordinateDataError(
            f"{path.name} lacks {scope} for {COORDINATE_VERSION}. "
            "Use a consistent CX release with the required WGS84 coordinate metadata."
        )
    return "EPSG:" + version.rsplit("epsg", 1)[1]


SCREEN_VERSION = "gulf-msl-v2"
SOURCES = ("df_boreholes.parquet", "df_azimuth.parquet", "df_points.parquet")
END_MD_LIMIT_FT = 0.5
STRICT_TVD_LIMIT_FT = 0.5
ESTIMATED_TVD_LIMIT_FT = 10.0
DisplayLevel = Literal["strict", "estimated", "relative"]


class MslCheck(NamedTuple):
    status: str
    rkb_ft: float | None
    stations: int
    display_level: DisplayLevel = "relative"
    end_md_delta_ft: float | None = None
    end_tvd_delta_ft: float | None = None
    points_end_tvd_delta_ft: float | None = None


def _display_level(status: str, md_delta: float | None, tvd_delta: float | None) -> DisplayLevel:
    # Only end_depth has passed the header, full station and path checks below.
    if status == "screened":
        return "strict"
    if (
        status == "end_depth"
        and md_delta is not None and abs(md_delta) <= END_MD_LIMIT_FT
        and tvd_delta is not None and abs(tvd_delta) <= ESTIMATED_TVD_LIMIT_FT
    ):
        return "estimated"
    return "relative"


def _difference(end: float | None, reported: float | None) -> float | None:
    if end is None or reported is None or not math.isfinite(end) or not math.isfinite(reported):
        return None
    # Subtract the source decimals before conversion back to JSON numbers.
    # Subtracting binary floats first can turn 8.7 ft into 8.700000000000728 ft.
    return float(Decimal(str(end)) - Decimal(str(reported)))


def survey_version(directory: Path) -> str:
    """Invalidate both eligibility and station caches if any input changes."""
    digest = hashlib.sha256(COORDINATE_VERSION.encode())
    for name in SOURCES:
        try:
            stat = (directory / name).stat()
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        except FileNotFoundError:
            stamp = None
        digest.update(f"{name}:{stamp}".encode())
    return f"{SCREEN_VERSION}-{digest.hexdigest()[:16]}"


# Compare the two releases by API and position in each file, not by a rounded
# MD join. Points publishes whole feet and six decimal places for coordinates.
# A missing, duplicated or extra station cannot silently shift a path.
_SCREEN = """
WITH boreholes AS (
    SELECT API_WELL_NUMBER AS api, RKB_ELEVATION AS rkb, BH_TOTAL_MD AS total_md,
           WELL_BORE_TVD AS total_tvd, WELL_TD_SS AS subsea
    FROM well_headers
    WHERE REGION_CODE = 'G'
      AND (? IS NULL OR API_WELL_NUMBER IN (SELECT UNNEST(?::VARCHAR[])))
), az AS (
    SELECT "API Number" AS api, MD, TVD, Longitude AS lon, Latitude AS lat,
           ROW_NUMBER() OVER station AS seq,
           MD - LAG(MD) OVER station AS d_md,
           TVD - LAG(TVD) OVER station AS d_tvd
    FROM survey_azimuth
    SEMI JOIN boreholes AS b ON "API Number" = b.api
    WINDOW station AS (PARTITION BY "API Number" ORDER BY file_row_number)
), pt AS (
    SELECT "API Number" AS api, "Survey Point MD" AS md, "Survey Point TVD" AS tvd,
           Longitude AS lon, Latitude AS lat,
           ROW_NUMBER() OVER (PARTITION BY "API Number" ORDER BY file_row_number) AS seq
    FROM survey_points
    SEMI JOIN boreholes AS b ON "API Number" = b.api
), comparison AS (
    SELECT api, COUNT(az.seq) AS stations, COUNT(pt.seq) AS point_count,
           COUNT(DISTINCT pt.md) AS distinct_md,
           BOOL_AND(COALESCE(
               ISFINITE(az.md) AND ISFINITE(az.tvd) AND ISFINITE(pt.md) AND ISFINITE(pt.tvd)
               AND az.lon BETWEEN -180 AND 180 AND pt.lon BETWEEN -180 AND 180
               AND az.lat BETWEEN -90 AND 90 AND pt.lat BETWEEN -90 AND 90
               AND ABS(az.md - pt.md) <= 0.50000001 AND ABS(az.tvd - pt.tvd) <= 0.50000001
               AND ABS(az.lon - pt.lon) <= 0.00000051 AND ABS(az.lat - pt.lat) <= 0.00000051,
               FALSE)) AS stations_match,
           BOOL_AND(az.md >= 0 AND az.tvd >= -0.005 AND az.tvd <= az.md + 0.01
                    AND (az.seq = 1 OR (az.d_md > 0 AND ABS(az.d_tvd) <= az.d_md + 0.02))) AS path_ok,
           ARG_MAX_NULL(az.md, az.seq) AS end_md, ARG_MAX_NULL(az.tvd, az.seq) AS end_tvd,
           ARG_MAX_NULL(pt.tvd, pt.md) AS point_end_tvd
    FROM az FULL JOIN pt USING (api, seq)
    GROUP BY api
)
SELECT api, rkb, COALESCE(stations, 0),
       CASE
         WHEN COALESCE(stations, 0) = 0 THEN 'no_survey'
         WHEN stations = 1 THEN 'single_station'
         WHEN NOT COALESCE(ISFINITE(rkb) AND rkb > 0
              AND ISFINITE(total_md) AND ISFINITE(total_tvd) AND ISFINITE(subsea)
              AND total_tvd > 0 AND subsea > 0 AND total_tvd - subsea = rkb, FALSE)
              THEN 'header'
         WHEN stations <> point_count OR stations <> distinct_md OR NOT stations_match
              THEN 'station_mismatch'
         WHEN path_ok IS NOT TRUE THEN 'invalid_path'
         WHEN ABS(end_md - total_md) <= ? AND ABS(end_tvd - total_tvd) <= ?
              AND point_end_tvd = total_tvd THEN 'screened'
         ELSE 'end_depth'
       END AS status, end_md, end_tvd, point_end_tvd, total_md, total_tvd
FROM boreholes LEFT JOIN comparison USING (api)
"""


def screen_wells(
    directory: Path, apis: list[str] | None = None, *, headers: pd.DataFrame | None = None,
    stations: tuple[pd.DataFrame, pd.DataFrame] | None = None,
) -> dict[str, MslCheck]:
    """Use the same Gulf checks for published data and in-memory Points/Azimuth previews."""
    paths = [directory / name for name in SOURCES]
    with duckdb.connect() as connection:
        connection.execute("SET threads = 4")
        if headers is None:
            check_map_coordinates(paths[0])
            connection.read_parquet(str(paths[0])).create_view("well_headers")
        else:
            connection.register("well_headers", headers)
        for index, name in enumerate(("survey_points", "survey_azimuth")):
            if stations is None:
                path = paths[2 - index]
                check_map_coordinates(path)
                connection.read_parquet(str(path), file_row_number=True).create_view(name)
            else:
                frame = stations[index]
                connection.register(name, frame.assign(file_row_number=range(len(frame))))
        rows = connection.execute(
            _SCREEN,
            [apis, apis, END_MD_LIMIT_FT, STRICT_TVD_LIMIT_FT],
        ).fetchall()
    checks = {}
    for api, rkb, count, status, end_md, end_tvd, point_tvd, total_md, total_tvd in rows:
        md_delta = _difference(end_md, total_md)
        tvd_delta = _difference(end_tvd, total_tvd)
        level = _display_level(status, md_delta, tvd_delta)
        checks[api] = MslCheck(
            status, float(rkb) if level != "relative" else None, count,
            level, md_delta, tvd_delta, _difference(point_tvd, total_tvd),
        )
    return checks


def coordinate_columns(data_dir, key, *, bottom=False, warnings=None):
    """Return validated WGS84 column names or explicit nulls for partial releases."""
    try:
        check_map_coordinates(parquet_path(data_dir, key), require_bottom=bottom)
    except (OSError, CoordinateDataError) as exc:
        if warnings is not None:
            warnings.append(str(exc))
        return "NULL::DOUBLE", "NULL::DOUBLE"
    prefix = ("BOTM_" if bottom else "SURF_") if key == "boreholes" else ""
    return prefix + "LATITUDE_WGS84", prefix + "LONGITUDE_WGS84"


def platform_distance_sql(borehole: str, structure: str) -> str:
    """Haversine distance in statute miles between published WGS84 positions."""
    well_lat = f"{borehole}.SURF_LATITUDE_WGS84"
    well_lon = f"{borehole}.SURF_LONGITUDE_WGS84"
    platform_lat = f"{structure}.LATITUDE_WGS84"
    platform_lon = f"{structure}.LONGITUDE_WGS84"
    return f"""
        CASE WHEN {well_lat} BETWEEN -90 AND 90 AND {well_lon} BETWEEN -180 AND 180
               AND {platform_lat} BETWEEN -90 AND 90 AND {platform_lon} BETWEEN -180 AND 180
        THEN 2 * 3958.7613 * ASIN(SQRT(LEAST(1.0,
            SIN(RADIANS({platform_lat} - {well_lat}) / 2) ^ 2
            + COS(RADIANS({well_lat})) * COS(RADIANS({platform_lat}))
            * SIN(RADIANS({platform_lon} - {well_lon}) / 2) ^ 2
        ))) END
    """


def nearby_platform_sql(borehole: str, structure: str) -> str:
    return f"""
        UPPER(TRIM({borehole}.SURF_AREA_CODE)) = UPPER(TRIM({structure}.AREA_CODE))
        AND REGEXP_REPLACE(UPPER(TRIM({borehole}.SURF_BLOCK_NUMBER)), '\\s+', '', 'g')
          = REGEXP_REPLACE(UPPER(TRIM({structure}.BLOCK_NUMBER)), '\\s+', '', 'g')
        AND ({platform_distance_sql(borehole, structure)}) <= 0.05
    """
