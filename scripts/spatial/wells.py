"""Spatial well selections, released station tracks, and WAR interval evidence."""

from __future__ import annotations

import json
import logging
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import duckdb
from pyarrow import ArrowException

from .selection import BufferSelection, filter_spatial_rows
from well_research_current import ResearchDataError, correction_detail
from well_research_msl import CoordinateDataError, MslCheck, check_map_coordinates, screen_wells, survey_version
from well_research_sources import Sources


CANONICAL_API_WELL_NUMBER_PATTERN = r"^\d{12}$"
Bounds = tuple[float, float, float, float]
Point = tuple[float, float]
Scope = Literal["surface", "bottom", "field", "surface_area", "bottom_area"]
TerrainSource = Literal["auto", "boem", "gebco", "bluetopo", "bluetopo_auto"]
Sample = dict[str, Any]

_SCOPE_COLUMNS = {
    "surface": "surface_block", "bottom": "bottom_block", "field": "field_code",
    "surface_area": "surface_area", "bottom_area": "bottom_area",
}
MAX_WELL_DETAILS = 800
_UNAVAILABLE = MslCheck("unavailable", None, 0)
_LOGGER = logging.getLogger(__name__)


def wellheads(data_directory: Path, apis: list[str]) -> tuple[dict[str, Point], str]:
    """Read one published WGS84 surface location per requested Gulf API, when available."""
    path = data_directory / "df_boreholes.parquet"
    try:
        before = path.stat()
        operation = check_map_coordinates(path)
        with duckdb.connect() as connection:
            rows = connection.execute("""
                SELECT DISTINCT API_WELL_NUMBER, SURF_LONGITUDE_WGS84, SURF_LATITUDE_WGS84
                FROM read_parquet(?)
                WHERE API_WELL_NUMBER IN (SELECT UNNEST(?::VARCHAR[])) AND REGION_CODE = 'G'
                  AND SURF_LONGITUDE_WGS84 BETWEEN -180 AND 180
                  AND SURF_LATITUDE_WGS84 BETWEEN -90 AND 90
            """, [str(path), apis]).fetchall()
        after = path.stat()
    except (OSError, ArrowException, duckdb.Error) as error:
        raise ResearchDataError("Published BSEE Gulf wellhead coordinates are unavailable.") from error
    if (before.st_ino, before.st_mtime_ns, before.st_size) != (after.st_ino, after.st_mtime_ns, after.st_size):
        raise ResearchDataError("Published BSEE wellhead coordinates changed. Retry the query.")
    counts = Counter(api for api, _, _ in rows)
    return {api: (lon, lat) for api, lon, lat in rows if counts[api] == 1}, operation


def _msl_fields(check: MslCheck) -> dict[str, Any]:
    return {
        "msl_status": check.status,
        "msl_display_level": check.display_level,
        "end_md_delta_ft": check.end_md_delta_ft,
        "end_tvd_delta_ft": check.end_tvd_delta_ft,
        "points_end_tvd_delta_ft": check.points_end_tvd_delta_ft,
    }


class BathymetryVersionChanged(ResearchDataError):
    """The raster publication changed during a well selection."""


class SurveyVersionChanged(ResearchDataError):
    """The survey or borehole inputs changed during a request."""


class SpatialWells(Sources):
    def __init__(self, data_directory: Path):
        super().__init__(data_directory)
        self._directory = self.data_directory
        self._boreholes = self._directory / "df_boreholes.parquet"
        self._azimuth = self._directory / "df_azimuth.parquet"

    @property
    def survey_version(self) -> str:
        return survey_version(self._directory)

    def _screen(self, apis: list[str], version: str) -> dict[str, MslCheck]:
        try:
            results = screen_wells(self._directory, apis) if apis else {}
        except (OSError, CoordinateDataError, duckdb.Error) as error:
            _LOGGER.warning("MSL screening unavailable, using relative depths: %s", error)
            results = {}
        if self.survey_version != version:
            raise SurveyVersionChanged("Survey inputs changed. Retry the query.")
        return {api: results.get(api, _UNAVAILABLE) for api in apis}

    def _candidates(
        self, bounds: Bounds | None, scope: Scope, code: str | None, api: str | None, apis: list[str] | None,
    ) -> list[dict]:
        filters = []
        parameters: list[Any] = [str(self._boreholes), CANONICAL_API_WELL_NUMBER_PATTERN]
        if bounds is not None:
            west, south, east, north = bounds
            filters.append("longitude BETWEEN ? AND ? AND latitude BETWEEN ? AND ?")
            parameters.extend([west, east, south, north])
        if code is not None:
            filters.append(f"{_SCOPE_COLUMNS[scope]} = ?")
            parameters.append(code)
        if apis is not None:
            # Exact detail pages must not include other wells at the same location.
            filters.append("api IN (SELECT UNNEST(?))")
            parameters.append(apis)
        if api is not None:
            filters.append(
                "EXISTS (SELECT 1 FROM gulf AS target WHERE target.api = ? "
                "AND target.original_longitude = gulf.original_longitude "
                "AND target.original_latitude = gulf.original_latitude)"
            )
            parameters.append(api)
        where = "WHERE " + " AND ".join(filters) if filters else ""

        with duckdb.connect() as connection:
            result = connection.execute(
                f"""
                WITH gulf AS (
                    SELECT
                        API_WELL_NUMBER AS api,
                        NULLIF(TRIM(WELL_NAME), '') AS well_name,
                        CASE WHEN ISFINITE(WATER_DEPTH) THEN WATER_DEPTH END AS water_depth_ft,
                        CASE WHEN ISFINITE(RKB_ELEVATION) THEN RKB_ELEVATION END AS rkb_elevation_ft,
                        NULLIF(UPPER(TRIM(SURF_AREA_CODE)), '') AS surface_area,
                        NULLIF(UPPER(TRIM(BOTM_AREA_CODE)), '') AS bottom_area,
                        NULLIF(UPPER(TRIM(SURF_AREA_CODE) || TRIM(SURF_BLOCK_NUMBER)), '') AS surface_block,
                        NULLIF(UPPER(TRIM(BOTM_AREA_CODE) || TRIM(BOTM_BLOCK_NUMBER)), '') AS bottom_block,
                        UPPER(COALESCE(NULLIF(TRIM(FIELD), ''), NULLIF(TRIM(BOTM_FLD_NAME_CD), ''))) AS field_code,
                        SURF_LONGITUDE AS original_longitude,
                        SURF_LATITUDE AS original_latitude,
                        SURF_LONGITUDE_WGS84 AS longitude,
                        SURF_LATITUDE_WGS84 AS latitude,
                        BOTM_LONGITUDE_WGS84 AS bottom_longitude,
                        BOTM_LATITUDE_WGS84 AS bottom_latitude
                    FROM read_parquet(?)
                    WHERE REGION_CODE = 'G'
                      AND REGEXP_FULL_MATCH(API_WELL_NUMBER, ?)
                      AND SURF_LONGITUDE_WGS84 BETWEEN -180 AND 180
                      AND SURF_LATITUDE_WGS84 BETWEEN -90 AND 90
                      AND SURF_LONGITUDE BETWEEN -180 AND 180
                      AND SURF_LATITUDE BETWEEN -90 AND 90
                )
                SELECT * FROM gulf
                {where}
                ORDER BY api
                """,
                parameters,
            )
            columns = [column[0] for column in result.description]
            return [dict(zip(columns, values)) for values in result.fetchall()]

    def section_candidates(self, points: list[Point], width_m: float) -> dict[str, dict]:
        """Include tracks entering the strip even when their wellhead is outside it."""
        return self._section_candidates(tuple(sorted(points)), width_m, self.survey_version)

    @lru_cache(maxsize=16)
    def _section_candidates(self, points: tuple[Point, ...], width_m: float, version: str) -> dict[str, dict]:
        check_map_coordinates(self._boreholes)
        rows = self._candidates(None, "surface", None, None, None)
        surface = BufferSelection(kind="buffer", geometry="surface", points=list(points), distance_m=width_m)
        selected = {row["api"]: row for row in filter_spatial_rows(rows, surface, data_directory=self._directory)}
        trajectory = BufferSelection(kind="buffer", geometry="trajectory", points=list(points), distance_m=width_m)
        # A wellhead hit already qualifies the API. The section projects its full survey later.
        remaining = [row for row in rows if row["api"] not in selected]
        if selected and not remaining:
            check_map_coordinates(self._azimuth)
        for row in filter_spatial_rows(
            remaining, trajectory, data_directory=self._directory, first_track_match=True,
        ):
            selected[row["api"]] = row
        if version != self.survey_version:
            raise SurveyVersionChanged("Survey inputs changed. Retry the section.")
        return selected


    def wells(
        self, terrain, *, spatial=None, pipeline_lines=None, source="auto", scope="surface",
        code=None, api=None, apis=None,
    ) -> dict:
        release = self.survey_version
        check_map_coordinates(self._boreholes, require_bottom=True)
        rows = self._candidates(None, scope, code, api, apis)
        if spatial is not None:
            rows = filter_spatial_rows(rows, spatial, data_directory=self._directory, pipeline_lines=pipeline_lines)

        locations = {}
        for row in rows:
            original = row.pop("original_longitude"), row.pop("original_latitude")
            row["_location"] = original
            locations.setdefault(original, (row["longitude"], row["latitude"]))
            if "spatial_distance_m" in row:
                row["distance_m"] = row.pop("spatial_distance_m")
            for field in ("spatial_point", "spatial_origin"):
                position = row.pop(field, None)
                if position is not None:
                    row[field + "_longitude"], row[field + "_latitude"] = position
            lon, lat = row["bottom_longitude"], row["bottom_latitude"]
            if lon is None or lat is None or not (-180 <= lon <= 180 and -90 <= lat <= 90):
                row["bottom_longitude"] = row["bottom_latitude"] = None

        version = terrain.version
        samples = dict(zip(locations, terrain.sample(list(locations.values()), source), strict=True))
        if terrain.version != version:
            raise BathymetryVersionChanged("Terrain inputs changed. Retry the query.")
        checks = self._screen([row["api"] for row in rows], release)
        statuses = Counter(check.status for check in checks.values())
        strict = sum(check.display_level == "strict" for check in checks.values())
        estimated = sum(check.display_level == "estimated" for check in checks.values())
        for row in rows:
            row.update(samples[row.pop("_location")])
            check = checks[row["api"]]
            row.update(_msl_fields(check))
            row["vertical_reference"] = "MSL" if check.rkb_ft is not None else None
        warnings = terrain.source_warnings(source)
        if rows:
            warnings.extend(self._apply_corrections(rows))
        return {
            "version": version, "survey_version": release, "warnings": warnings,
            "msl_count": strict + estimated,
            "msl_strict_count": strict, "msl_estimated_count": estimated,
            "coverage": {
                "selection_relative_only_count": len(rows) - strict - estimated - statuses["single_station"] - statuses["no_survey"],
                "selection_single_point_count": statuses["single_station"],
                "selection_no_survey_count": statuses["no_survey"],
            },
            "total_count": len(rows), "rows": rows,
            "locations": len(locations),
            "valid_samples": sum(sample["elevation_m"] is not None for sample in samples.values()),
        }

    def tracks(self, apis: list[str], *, include_original: bool = False) -> dict[str, Any]:
        # Use borehole region membership instead of inferring a region from API digits.
        release = self.survey_version
        check_map_coordinates(self._boreholes)
        with duckdb.connect() as connection:
            allowed = connection.execute(
                """
                SELECT API_WELL_NUMBER
                FROM read_parquet(?)
                WHERE REGION_CODE = 'G' AND API_WELL_NUMBER IN (SELECT UNNEST(?))
                """,
                [str(self._boreholes), apis],
            ).fetchall()
            gulf_apis = {api for (api,) in allowed}
            stations: dict[str, list[tuple[float | None, ...]]] = {
                api: [] for api in apis if api in gulf_apis
            }
            if not stations:
                return {"survey_version": release, "tracks": []}

            check_map_coordinates(self._azimuth)
            # Keep the display request compact. CSV export additionally carries
            # the source coordinates and angles at each unsimplified station.
            original = """
                , CASE WHEN ISFINITE(Longitude) THEN Longitude END
                , CASE WHEN ISFINITE(Latitude) THEN Latitude END
                , CASE WHEN ISFINITE("Deviation Angle") THEN "Deviation Angle" END
                , CASE WHEN ISFINITE(Azimuth) THEN Azimuth END
            """ if include_original else ""
            result = connection.execute(
                f"""
                SELECT "API Number",
                       CASE WHEN Longitude_WGS84 BETWEEN -180 AND 180 THEN Longitude_WGS84 END,
                       CASE WHEN Latitude_WGS84 BETWEEN -90 AND 90 THEN Latitude_WGS84 END,
                       CASE WHEN ISFINITE(MD) THEN MD END,
                       CASE WHEN ISFINITE(TVD) THEN TVD END
                       {original}
                FROM read_parquet(?, file_row_number = true)
                WHERE "API Number" IN (SELECT UNNEST(?))
                ORDER BY file_row_number
                """,
                [str(self._azimuth), list(stations)],
            )
            for row in result.fetchall():
                stations[row[0]].append(row[1:])
        checks = self._screen(list(stations), release)
        if self.survey_version != release:
            raise SurveyVersionChanged("Survey inputs changed. Retry the selection.")
        return {
            "survey_version": release,
            "tracks": [
                {
                    "api": api, "stations": points,
                    **_msl_fields(checks[api]), "msl_rkb_ft": checks[api].rkb_ft,
                }
                for api, points in stations.items()
            ],
        }


    def _apply_corrections(self, rows):
        selected = {row["api"]: row for row in rows}
        corrections = []
        try:
            state = json.loads((self._directory / ".etl_state.json").read_bytes())
            published = self.publication["completed_at"]
            for task in ("boreholes", "trajectory"):
                entry = state["tasks"].get(task, {})
                if "corrections" not in entry:
                    continue
                if entry.get("published_at") != published:
                    raise ValueError("Correction and CX publications have different dates.")
                for item in entry["corrections"]:
                    api = item["key"]["API_WELL_NUMBER"]
                    if item["outcome"] != "applied" or api not in selected:
                        continue
                    detail = correction_detail(item)
                    if task == "trajectory":
                        corrections.append((api, "well_patches", detail | {"run": item["key"]["run"]}))
                        continue
                    changes = {k: [item["source"][k], value] for k, value in item.get("set", item["effective"]).items()
                               if value != item["source"][k]}
                    rkb = changes.pop("RKB_ELEVATION", None)
                    if rkb and rkb[1] == selected[api]["rkb_elevation_ft"]:
                        corrections.append((api, "rkb_correction", detail | {"reported_ft": rkb[0], "effective_ft": rkb[1]}))
                    if changes:
                        corrections.append((api, "well_patches", detail | {"changes": changes}))
        except (OSError, ResearchDataError, ValueError, TypeError, KeyError, AttributeError):
            return ["Correction history unavailable for this CX publication."]
        for api, field, record in corrections:
            if field == "well_patches":
                selected[api].setdefault(field, []).append(record)
            else:
                selected[api][field] = record
        return []

    def war_casing_rows(
        self, apis: list[str], record_id: str | None = None,
    ) -> dict[str, list[dict]] | None:
        """Read a requested WAR or the latest WAR with tubular data for each API."""
        if not apis:
            return {}
        try:
            summaries = self._dataset("df_mv_war_tubular_summaries.parquet")
            properties = self._dataset("df_mv_war_tubular_summaries_prop.parquet")
            war_main = self._dataset("df_WAR_main.parquet")
        except ResearchDataError:
            return None
        rows = self._rows(
            f"""
            WITH reports AS (
                SELECT API_WELL_NUMBER, SN_WAR, COALESCE(WAR_END_DT, WAR_START_DT) AS record_date
                FROM read_parquet('{war_main}') AS war
                SEMI JOIN read_parquet('{summaries}') AS c ON c.SN_WAR_FK = war.SN_WAR
                WHERE API_WELL_NUMBER IN (SELECT UNNEST(?)) AND (? IS NULL OR SN_WAR = ?)
                QUALIFY row_number() OVER (
                    PARTITION BY API_WELL_NUMBER ORDER BY record_date DESC NULLS LAST, SN_WAR DESC
                ) = 1
            ), specifications AS (
                SELECT *, count(*) OVER (PARTITION BY SN_WAR_FK, SN_WAR_CSNG_INTV) AS spec_count
                FROM (
                    SELECT DISTINCT * FROM read_parquet('{summaries}')
                    WHERE SN_WAR_FK IN (SELECT SN_WAR FROM reports)
                )
            ), reported_depths AS (
                SELECT DISTINCT SN_WAR_FK, SN_WAR_CSNG_INTV_FK,
                    CSNG_SETTING_TOP_MD, CSNG_SETTING_BOTM_MD
                FROM read_parquet('{properties}')
                WHERE SN_WAR_FK IN (SELECT SN_WAR FROM reports)
            ), depths AS (
                SELECT *, count(*) OVER segment AS depth_count,
                    row_number() OVER segment AS depth_index
                FROM reported_depths
                WINDOW segment AS (PARTITION BY SN_WAR_FK, SN_WAR_CSNG_INTV_FK)
            )
            SELECT
                war.API_WELL_NUMBER AS api, war.SN_WAR AS record_id,
                war.record_date,
                NULL::BIGINT AS interval_number,
                summary.CSNG_INTV_TYPE_CD AS interval_type_code,
                NULL::VARCHAR AS interval_name,
                summary.CSNG_HOLE_SIZE AS hole_size_source,
                summary.CASING_SIZE AS casing_size_source,
                summary.CASING_WEIGHT AS casing_weight_source,
                summary.CASING_GRADE AS casing_grade,
                summary.spec_count > 1 AND coalesce(property.depth_count, 0) > 1 AS ambiguous_depth,
                CASE WHEN NOT ambiguous_depth THEN property.CSNG_SETTING_TOP_MD END AS top_depth,
                CASE WHEN NOT ambiguous_depth THEN property.CSNG_SETTING_BOTM_MD END AS bottom_depth,
                NULL::DOUBLE AS bottom_tvd,
                summary.SN_WAR_CSNG_INTV AS _cement_key,
                summary.CSNG_CEMENT_VOL AS cement_volume_source,
                summary.CSNG_LINER_TEST_PRSS AS burst_psi,
                summary.CSNG_SHOE_TEST_PRSS AS collapse_psi
            FROM reports AS war
            JOIN specifications AS summary
              ON war.SN_WAR = summary.SN_WAR_FK
            LEFT JOIN depths AS property
              ON CAST(summary.SN_WAR_CSNG_INTV AS VARCHAR)
                 = property.SN_WAR_CSNG_INTV_FK
             AND summary.SN_WAR_FK = property.SN_WAR_FK
             -- A single specification can span several depths. For a
             -- many-to-many key, retain each spec once without guessing.
             AND (summary.spec_count = 1 OR property.depth_index = 1)
            ORDER BY api, bottom_depth NULLS LAST, summary.SN_WAR_CSNG_INTV,
                summary.CASING_WEIGHT, summary.CASING_GRADE
            """,
            [apis, record_id, record_id],
        )
        grouped = {}
        for row in rows:
            grouped.setdefault(row.pop("api"), []).append(row)
        return grouped
