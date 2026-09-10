"""Standalone DuckDB aggregates matching the CX dashboard repository."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

import duckdb


BOREHOLES_FILE = "df_boreholes.parquet"
TRAJECTORY_FILE = "df_wellpath_metrics.parquet"
PRODUCTION_FILE = "df_gom_production.parquet"
PIPELINES_FILE = "df_pipeline_permit_segments.parquet"
STRUCTURES_FILE = "df_gom_structure.parquet"
APD_FILE = "df_apd_main.parquet"
APM_FILE = "df_apm_applications.parquet"
DECOM_TOTALS_FILE = "df_mv_decom_cost_totals.parquet"

REQUIRED_FILES = (
    BOREHOLES_FILE,
    TRAJECTORY_FILE,
    PRODUCTION_FILE,
    PIPELINES_FILE,
    STRUCTURES_FILE,
    APD_FILE,
    APM_FILE,
    DECOM_TOTALS_FILE,
)

WATER_DEPTH_BANDS = (
    ("<200", None, 200),
    ("200–499", 200, 500),
    ("500–999", 500, 1_000),
    ("1,000–1,999", 1_000, 2_000),
    ("2,000–4,999", 2_000, 5_000),
    ("≥5,000", 5_000, None),
)


class DashboardDataError(RuntimeError):
    """Base error for dashboard data that cannot be served."""

    def __init__(self, message: str, missing_datasets: list[str] | None = None):
        self.missing_datasets = missing_datasets or []
        super().__init__(message)


class DashboardDataUnavailable(DashboardDataError):
    """Raised when a dashboard source Parquet is not published."""

    def __init__(self, missing_datasets: list[str]):
        super().__init__(
            "Missing dashboard datasets: " + ", ".join(missing_datasets),
            missing_datasets,
        )


class DashboardDataReadError(DashboardDataError):
    """Raised when published dashboard data cannot be read."""

    def __init__(self):
        super().__init__("Published dashboard data could not be read.")


def _sql_path(path: Path) -> str:
    return path.as_posix().replace("'", "''")


def _rows(
    connection: duckdb.DuckDBPyConnection,
    sql: str,
    parameters: list[Any] | None = None,
) -> list[dict[str, Any]]:
    result = connection.execute(sql, parameters or [])
    columns = [column[0] for column in result.description]
    return [dict(zip(columns, row)) for row in result.fetchall()]


def _share(value: int, total: int) -> float:
    return round(value / total, 6) if total else 0.0


def _date_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


class DashboardRepository:
    """Build all dashboard values from processed Parquet files."""

    def __init__(self, data_directory: Path):
        self.data_directory = data_directory.resolve()
        self._cache: tuple[dict[str, Any], list[dict[str, Any]], list[str]] | None = None
        self._cache_signature: tuple[tuple[str, int], ...] | None = None
        self._lock = Lock()

    def _paths(self) -> dict[str, Path]:
        paths = {
            filename: (self.data_directory / filename).resolve()
            for filename in REQUIRED_FILES
        }
        missing = [
            filename
            for filename, path in paths.items()
            if path.parent != self.data_directory or not path.is_file()
        ]
        if missing:
            raise DashboardDataUnavailable(missing)
        return paths

    @staticmethod
    def _signature(paths: dict[str, Path]) -> tuple[tuple[str, int], ...]:
        return tuple(
            (filename, paths[filename].stat().st_mtime_ns)
            for filename in REQUIRED_FILES
        )

    def modified_at(self) -> str | None:
        paths = self._paths()
        timestamp = max(path.stat().st_mtime for path in paths.values())
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()

    def query(self) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
        paths = self._paths()
        signature = self._signature(paths)
        if self._cache is not None and signature == self._cache_signature:
            return self._cache

        with self._lock:
            paths = self._paths()
            signature = self._signature(paths)
            if self._cache is not None and signature == self._cache_signature:
                return self._cache
            try:
                with duckdb.connect() as connection:
                    replacement = self._build(connection, paths, signature)
            except duckdb.Error as error:
                raise DashboardDataReadError() from error
            self._cache = replacement
            self._cache_signature = signature
            return replacement

    def _build(
        self,
        connection: duckdb.DuckDBPyConnection,
        paths: dict[str, Path],
        signature: tuple[tuple[str, int], ...],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
        aliases = {
            "boreholes": BOREHOLES_FILE,
            "trajectory": TRAJECTORY_FILE,
            "production": PRODUCTION_FILE,
            "pipelines": PIPELINES_FILE,
            "structures": STRUCTURES_FILE,
            "apd": APD_FILE,
            "apm": APM_FILE,
            "decom_totals": DECOM_TOTALS_FILE,
        }
        for alias, filename in aliases.items():
            where_sql = (
                " WHERE UPPER(TRIM(REGION_CODE)) = 'G'"
                if alias == "boreholes"
                else ""
            )
            connection.execute(
                f"CREATE TEMP VIEW {alias} AS "
                f"SELECT * FROM read_parquet('{_sql_path(paths[filename])}')"
                f"{where_sql}"
            )

        overview, snapshot, overview_stats = self._overview(connection, signature)
        wells, well_stats = self._wells(connection)
        production, production_warnings = self._production(
            connection,
            snapshot["latest_complete_production_year"],
        )
        pipelines = self._pipelines(connection)
        platforms = self._platforms(connection)
        applications = self._applications(connection)
        decommissioning = self._decommissioning(connection)
        overview["borehole_count"] = well_stats["borehole_count"]
        warnings = [
            "Operator names are shown as reported; parent companies are not consolidated.",
            (
                f"Pipeline source has {snapshot['pipeline_source_row_count']:,} "
                f"authorization rows for "
                f"{snapshot['pipeline_unique_segment_count']:,} physical segments; "
                "dashboard totals use one row per segment_number."
            ),
            (
                f"MD/TVD distributions exclude {wells['md_summary']['excluded_count']:,} "
                f"and {wells['tvd_summary']['excluded_count']:,} missing or non-positive "
                "values, respectively."
            ),
            *production_warnings,
        ]

        current_year = datetime.now(timezone.utc).year
        if well_stats["latest_spud_year"] == current_year:
            warnings.append("Current-year spud counts are year-to-date.")

        data_updated_at = datetime.fromtimestamp(
            max(mtime for _, mtime in signature) / 1_000_000_000,
            tz=timezone.utc,
        ).isoformat()
        snapshot["generated_at"] = datetime.now(timezone.utc).isoformat()
        snapshot["data_updated_at"] = data_updated_at

        data = {
            "snapshot": snapshot,
            "overview": overview,
            "wells": wells,
            "production": production,
            "pipelines": pipelines,
            "platforms": platforms,
            "applications": applications,
            "decommissioning": decommissioning,
        }

        source_stats = {
            BOREHOLES_FILE: well_stats,
            TRAJECTORY_FILE: {
                "record_count": well_stats["trajectory_record_count"],
                "earliest_date": well_stats["trajectory_earliest_date"],
                "latest_date": well_stats["trajectory_latest_date"],
            },
            **overview_stats["sources"],
        }
        coverage = [
            {
                "source": filename,
                "record_count": int(source_stats[filename]["record_count"]),
                "earliest_date": _date_text(
                    source_stats[filename].get("earliest_date")
                ),
                "latest_date": _date_text(source_stats[filename].get("latest_date")),
                "status": (
                    "partial"
                    if filename == PRODUCTION_FILE
                    and overview_stats["production_latest_year_months"] not in (None, 12)
                    else "available"
                ),
                "warning": (
                    production_warnings[-1]
                    if filename == PRODUCTION_FILE and production_warnings
                    else None
                ),
            }
            for filename in REQUIRED_FILES
        ]
        return data, coverage, warnings

    def _overview(
        self,
        connection: duckdb.DuckDBPyConnection,
        signature: tuple[tuple[str, int], ...],
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        production = _rows(
            connection,
            """
            WITH annual AS (
                SELECT YEAR("Production Date") AS production_year,
                       COUNT(DISTINCT MONTH("Production Date")) AS month_count
                FROM production
                WHERE "Production Date" IS NOT NULL
                GROUP BY 1
            )
            SELECT (SELECT COUNT(*) FROM production) AS record_count,
                   (SELECT MIN("Production Date") FROM production) AS earliest_date,
                   (SELECT MAX("Production Date") FROM production) AS latest_date,
                   (SELECT MAX(production_year) FROM annual
                    WHERE month_count = 12) AS latest_complete_year,
                   (SELECT month_count FROM annual
                    ORDER BY production_year DESC LIMIT 1) AS latest_year_months
            """,
        )[0]
        latest_date = production["latest_date"]
        producing_wells = 0
        if latest_date is not None:
            producing_wells = int(
                _rows(
                    connection,
                    """
                    SELECT COUNT(DISTINCT NULLIF(TRIM("Api Well Number"), '')) AS value
                    FROM production
                    WHERE "Production Date" = ?
                      AND (COALESCE("Monthly Oil Volume", 0) > 0
                           OR COALESCE("Monthly Gas Volume", 0) > 0
                           OR COALESCE("Monthly Water Volume", 0) > 0)
                    """,
                    [latest_date],
                )[0]["value"]
                or 0
            )

        connection.execute(
            """
            CREATE TEMP TABLE dashboard_pipeline_segments AS
            SELECT TRIM(segment_number) AS segment_number,
                   MAX(NULLIF(TRIM(status_code), '')) AS status_code,
                   MAX(NULLIF(TRIM(product_code), '')) AS product_code,
                   MAX(NULLIF(TRIM(operator_name), '')) AS operator_name,
                   MAX(TRY_CAST(REPLACE(NULLIF(TRIM(segment_length_ft), ''), ',', '')
                       AS DOUBLE))
                       AS segment_length_ft
            FROM pipelines
            WHERE NULLIF(TRIM(segment_number), '') IS NOT NULL
            GROUP BY 1
            """
        )
        pipeline = _rows(
            connection,
            """
            SELECT (SELECT COUNT(*) FROM pipelines) AS source_row_count,
                   COUNT(*) AS unique_segment_count,
                   COALESCE(SUM(segment_length_ft)
                       FILTER (WHERE status_code = 'ACT'), 0) * 0.0003048
                       AS active_length_km,
                   (SELECT MIN(approved_date) FROM pipelines) AS earliest_date,
                   (SELECT MAX(approved_date) FROM pipelines) AS latest_date
            FROM dashboard_pipeline_segments
            """,
        )[0]
        structures = _rows(
            connection,
            """
            SELECT COUNT(DISTINCT CONCAT(TRIM(COMPLEX_ID_NUM), ':',
                                         TRIM(STRUCTURE_NUMBER))) AS record_count,
                   COUNT(DISTINCT CONCAT(TRIM(COMPLEX_ID_NUM), ':',
                                         TRIM(STRUCTURE_NUMBER)))
                       FILTER (WHERE REMOVAL_DATE IS NULL) AS active_count,
                   MIN(TRY_STRPTIME(TRIM(INSTALL_DATE), '%m/%d/%Y')) AS earliest_date,
                   GREATEST(MAX(TRY_STRPTIME(TRIM(INSTALL_DATE), '%m/%d/%Y')),
                            MAX(REMOVAL_DATE)) AS latest_date
            FROM structures
            """,
        )[0]
        apd = _rows(
            connection,
            """
            SELECT COUNT(*) AS record_count,
                   COUNT(DISTINCT NULLIF(TRIM(SN_APD), '')) AS application_count,
                   MIN(APD_STATUS_DT) AS earliest_date,
                   MAX(APD_STATUS_DT) AS latest_date
            FROM apd
            """,
        )[0]
        apm = _rows(
            connection,
            """
            SELECT COUNT(*) AS record_count,
                   COUNT(DISTINCT NULLIF(TRIM(application_id), '')) AS application_count,
                   MIN(application_status_date) AS earliest_date,
                   MAX(application_status_date) AS latest_date
            FROM apm
            """,
        )[0]
        decom = _rows(
            connection,
            "SELECT COUNT(*) AS record_count FROM decom_totals",
        )[0]

        production_period = (
            latest_date.strftime("%Y-%m") if latest_date is not None else None
        )
        overview = {
            "borehole_count": 0,
            "producing_well_count_latest_month": producing_wells,
            "production_record_count": int(production["record_count"] or 0),
            "production_start_period": (
                production["earliest_date"].strftime("%Y-%m")
                if production["earliest_date"] is not None
                else None
            ),
            "production_end_period": production_period,
            "active_pipeline_length_km": round(
                float(pipeline["active_length_km"] or 0), 3
            ),
            "application_count": int(apd["application_count"] or 0)
            + int(apm["application_count"] or 0),
            "active_structure_count": int(structures["active_count"] or 0),
            "total_structure_count": int(structures["record_count"] or 0),
        }
        snapshot = {
            "generated_at": "",
            "data_updated_at": None,
            "latest_complete_production_year": (
                int(production["latest_complete_year"])
                if production["latest_complete_year"] is not None
                else None
            ),
            "production_latest_period": production_period,
            "pipeline_source_row_count": int(pipeline["source_row_count"] or 0),
            "pipeline_unique_segment_count": int(
                pipeline["unique_segment_count"] or 0
            ),
        }
        stats = {
            "production_latest_year_months": (
                int(production["latest_year_months"])
                if production["latest_year_months"] is not None
                else None
            ),
            "sources": {
                PRODUCTION_FILE: production,
                PIPELINES_FILE: {
                    "record_count": pipeline["source_row_count"],
                    "earliest_date": pipeline["earliest_date"],
                    "latest_date": pipeline["latest_date"],
                },
                STRUCTURES_FILE: structures,
                APD_FILE: apd,
                APM_FILE: apm,
                DECOM_TOTALS_FILE: decom,
            },
        }
        return overview, snapshot, stats

    def _wells(
        self,
        connection: duckdb.DuckDBPyConnection,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        summary = _rows(
            connection,
            """
            SELECT COUNT(*) AS record_count,
                   COUNT(DISTINCT NULLIF(TRIM(API_WELL_NUMBER), '')) AS borehole_count,
                   MIN(WELL_SPUD_DATE) AS earliest_date,
                   MAX(WELL_SPUD_DATE) AS latest_date
            FROM boreholes
            """,
        )[0]
        borehole_count = int(summary["borehole_count"] or 0)

        spud_values = {
            int(row["period"]): int(row["well_count"])
            for row in _rows(
                connection,
                """
                SELECT YEAR(WELL_SPUD_DATE) AS period,
                       COUNT(DISTINCT NULLIF(TRIM(API_WELL_NUMBER), '')) AS well_count
                FROM boreholes
                WHERE WELL_SPUD_DATE IS NOT NULL
                GROUP BY 1 ORDER BY 1
                """,
            )
        }
        current_year = datetime.now(timezone.utc).year
        spuds: list[dict[str, Any]] = []
        if spud_values:
            first_year, last_year = min(spud_values), max(spud_values)
            counts = {year: spud_values.get(year, 0) for year in range(first_year, last_year + 1)}
            for year in range(first_year, last_year + 1):
                trailing = None
                if year >= first_year + 4:
                    trailing = round(
                        sum(counts[item] for item in range(year - 4, year + 1)) / 5,
                        1,
                    )
                spuds.append(
                    {
                        "period": year,
                        "well_count": counts[year],
                        "trailing_five_year_average": trailing,
                        "coverage_status": "partial" if year == current_year else "complete",
                    }
                )

        status_rows = _rows(
            connection,
            """
            SELECT COALESCE(NULLIF(TRIM(BOREHOLE_STAT_CD), ''), 'UNKNOWN') AS label,
                   COUNT(DISTINCT NULLIF(TRIM(API_WELL_NUMBER), '')) AS value
            FROM boreholes
            GROUP BY 1 ORDER BY value DESC, label
            """,
        )
        status_counts = [
            {
                "label": row["label"],
                "value": int(row["value"]),
                "share": _share(int(row["value"]), borehole_count),
            }
            for row in status_rows
        ]

        water_rows = _rows(
            connection,
            """
            SELECT CASE
                       WHEN WATER_DEPTH < 200 THEN '<200'
                       WHEN WATER_DEPTH < 500 THEN '200–499'
                       WHEN WATER_DEPTH < 1000 THEN '500–999'
                       WHEN WATER_DEPTH < 2000 THEN '1,000–1,999'
                       WHEN WATER_DEPTH < 5000 THEN '2,000–4,999'
                       ELSE '≥5,000'
                   END AS label,
                   COUNT(DISTINCT NULLIF(TRIM(API_WELL_NUMBER), '')) AS well_count
            FROM boreholes
            WHERE TRY_CAST(WATER_DEPTH AS DOUBLE) > 0
            GROUP BY 1
            """,
        )
        water_counts = {row["label"]: int(row["well_count"]) for row in water_rows}
        water_total = sum(water_counts.values())
        water_depth_bands = [
            {
                "label": label,
                "lower_bound_ft": lower,
                "upper_bound_ft": upper,
                "well_count": water_counts.get(label, 0),
                "share": _share(water_counts.get(label, 0), water_total),
            }
            for label, lower, upper in WATER_DEPTH_BANDS
        ]

        operator_rows = _rows(
            connection,
            """
            SELECT NULLIF(TRIM(COMPANY_NAME), '') AS operator,
                   COUNT(DISTINCT NULLIF(TRIM(API_WELL_NUMBER), '')) AS well_count
            FROM boreholes
            WHERE NULLIF(TRIM(COMPANY_NAME), '') IS NOT NULL
            GROUP BY 1 ORDER BY well_count DESC, operator LIMIT 12
            """,
        )
        operator_depth: list[dict[str, Any]] = []
        if operator_rows:
            operators = [row["operator"] for row in operator_rows]
            placeholders = ", ".join("?" for _ in operators)
            matrix_rows = _rows(
                connection,
                f"""
                SELECT TRIM(COMPANY_NAME) AS operator,
                       CASE
                           WHEN WATER_DEPTH < 200 THEN '<200'
                           WHEN WATER_DEPTH < 500 THEN '200–499'
                           WHEN WATER_DEPTH < 1000 THEN '500–999'
                           WHEN WATER_DEPTH < 2000 THEN '1,000–1,999'
                           WHEN WATER_DEPTH < 5000 THEN '2,000–4,999'
                           ELSE '≥5,000'
                       END AS depth_band,
                       COUNT(DISTINCT NULLIF(TRIM(API_WELL_NUMBER), '')) AS well_count
                FROM boreholes
                WHERE TRY_CAST(WATER_DEPTH AS DOUBLE) > 0
                  AND TRIM(COMPANY_NAME) IN ({placeholders})
                GROUP BY 1, 2
                """,
                operators,
            )
            values = {
                (row["operator"], row["depth_band"]): int(row["well_count"])
                for row in matrix_rows
            }
            for rank, operator in enumerate(operators, start=1):
                for label, _, _ in WATER_DEPTH_BANDS:
                    operator_depth.append(
                        {
                            "operator": operator,
                            "operator_rank": rank,
                            "depth_band": label,
                            "well_count": values.get((operator, label), 0),
                        }
                    )

        deepwater_rows = _rows(
            connection,
            """
            SELECT YEAR(WELL_SPUD_DATE) AS period,
                   COUNT(DISTINCT NULLIF(TRIM(API_WELL_NUMBER), ''))
                       FILTER (WHERE WATER_DEPTH < 1000) AS shallow_count,
                   COUNT(DISTINCT NULLIF(TRIM(API_WELL_NUMBER), ''))
                       FILTER (WHERE WATER_DEPTH >= 1000) AS deepwater_count
            FROM boreholes
            WHERE WELL_SPUD_DATE IS NOT NULL AND TRY_CAST(WATER_DEPTH AS DOUBLE) > 0
            GROUP BY 1 ORDER BY 1
            """,
        )
        deepwater = []
        for row in deepwater_rows:
            shallow = int(row["shallow_count"] or 0)
            deep = int(row["deepwater_count"] or 0)
            total = shallow + deep
            period = int(row["period"])
            deepwater.append(
                {
                    "period": period,
                    "shallow_count": shallow,
                    "deepwater_count": deep,
                    "shallow_share": _share(shallow, total),
                    "deepwater_share": _share(deep, total),
                    "coverage_status": "partial" if period == current_year else "complete",
                }
            )

        depth_summaries = _rows(
            connection,
            """
            WITH measurements AS (
                SELECT 'md' AS metric, TRY_CAST(BH_TOTAL_MD AS DOUBLE) AS value FROM boreholes
                UNION ALL
                SELECT 'tvd', TRY_CAST(WELL_BORE_TVD AS DOUBLE) FROM boreholes
            )
            SELECT metric,
                   SUM(CASE WHEN value > 0 THEN 1 ELSE 0 END) AS valid_count,
                   SUM(CASE WHEN value IS NULL OR value <= 0 THEN 1 ELSE 0 END) AS excluded_count,
                   QUANTILE_CONT(value, 0.5) FILTER (WHERE value > 0) AS median_ft,
                   QUANTILE_CONT(value, 0.9) FILTER (WHERE value > 0) AS p90_ft
            FROM measurements GROUP BY 1
            """,
        )
        summaries = {
            row["metric"]: {
                "valid_count": int(row["valid_count"] or 0),
                "excluded_count": int(row["excluded_count"] or 0),
                "median_ft": round(float(row["median_ft"]), 1) if row["median_ft"] is not None else None,
                "p90_ft": round(float(row["p90_ft"]), 1) if row["p90_ft"] is not None else None,
            }
            for row in depth_summaries
        }
        histogram_rows = _rows(
            connection,
            """
            WITH measurements AS (
                SELECT 'md' AS metric, TRY_CAST(BH_TOTAL_MD AS DOUBLE) AS value FROM boreholes
                UNION ALL
                SELECT 'tvd', TRY_CAST(WELL_BORE_TVD AS DOUBLE) FROM boreholes
            )
            SELECT metric,
                   CASE WHEN value >= 30000 THEN 30000
                        ELSE CAST(FLOOR(value / 2000) * 2000 AS INTEGER) END AS lower_bound,
                   COUNT(*) AS well_count
            FROM measurements
            WHERE value > 0
            GROUP BY 1, 2
            """,
        )
        histogram_counts = {
            (row["metric"], int(row["lower_bound"])): int(row["well_count"])
            for row in histogram_rows
        }

        def distribution(metric: str) -> list[dict[str, Any]]:
            valid = summaries[metric]["valid_count"]
            result = []
            for lower in [*range(0, 30_000, 2_000), 30_000]:
                upper = lower + 2_000 if lower < 30_000 else None
                count = histogram_counts.get((metric, lower), 0)
                label = (
                    f"{lower:,}–{upper - 1:,}" if upper is not None else "30,000+"
                )
                result.append(
                    {
                        "label": label,
                        "lower_bound_ft": lower,
                        "upper_bound_ft": upper,
                        "well_count": count,
                        "share": _share(count, valid),
                    }
                )
            return result

        trajectory_summary = _rows(
            connection,
            "SELECT COUNT(*) AS record_count FROM trajectory",
        )[0]
        trajectory_rows = _rows(
            connection,
            """
            WITH spuds AS (
                SELECT TRIM(API_WELL_NUMBER) AS api,
                       MIN(WELL_SPUD_DATE) AS spud_date
                FROM boreholes
                WHERE NULLIF(TRIM(API_WELL_NUMBER), '') IS NOT NULL
                GROUP BY 1
            ), joined AS (
                SELECT YEAR(spud_date) AS period,
                       LOWER(TRIM(calc_trajectory_type)) AS trajectory_type,
                       TRIM("API Number") AS api
                FROM trajectory JOIN spuds ON TRIM("API Number") = spuds.api
                WHERE spud_date IS NOT NULL
                  AND LOWER(TRIM(calc_trajectory_type)) IN
                      ('vertical', 'directional', 'horizontal')
            )
            SELECT period,
                   COUNT(DISTINCT api) FILTER (WHERE trajectory_type = 'vertical') AS vertical_count,
                   COUNT(DISTINCT api) FILTER (WHERE trajectory_type = 'directional') AS directional_count,
                   COUNT(DISTINCT api) FILTER (WHERE trajectory_type = 'horizontal') AS horizontal_count
            FROM joined GROUP BY 1 ORDER BY 1
            """,
        )
        trajectory = []
        for row in trajectory_rows:
            vertical = int(row["vertical_count"] or 0)
            directional = int(row["directional_count"] or 0)
            horizontal = int(row["horizontal_count"] or 0)
            total = vertical + directional + horizontal
            period = int(row["period"])
            trajectory.append(
                {
                    "period": period,
                    "vertical_count": vertical,
                    "directional_count": directional,
                    "horizontal_count": horizontal,
                    "vertical_share": _share(vertical, total),
                    "directional_share": _share(directional, total),
                    "horizontal_share": _share(horizontal, total),
                    "coverage_status": "partial" if period == current_year else "complete",
                }
            )

        data = {
            "spuds_by_year": spuds,
            "status_counts": status_counts,
            "water_depth_bands": water_depth_bands,
            "operator_water_depth": operator_depth,
            "deepwater_by_year": deepwater,
            "md_distribution": distribution("md"),
            "tvd_distribution": distribution("tvd"),
            "md_summary": summaries["md"],
            "tvd_summary": summaries["tvd"],
            "trajectory_by_year": trajectory,
        }
        stats = {
            "record_count": int(summary["record_count"] or 0),
            "borehole_count": borehole_count,
            "earliest_date": summary["earliest_date"],
            "latest_date": summary["latest_date"],
            "latest_spud_year": max(spud_values) if spud_values else None,
            "trajectory_record_count": int(trajectory_summary["record_count"] or 0),
            "trajectory_earliest_date": summary["earliest_date"],
            "trajectory_latest_date": summary["latest_date"],
        }
        # The overview uses the canonical distinct borehole count computed here.
        return data, stats

    def _production(
        self,
        connection: duckdb.DuckDBPyConnection,
        latest_complete_year: int | None,
    ) -> tuple[dict[str, Any], list[str]]:
        annual_rows = _rows(
            connection,
            """
            SELECT YEAR("Production Date") AS period,
                   COUNT(DISTINCT MONTH("Production Date")) AS month_count,
                   SUM(COALESCE("Monthly Oil Volume", 0)) AS oil_bbl,
                   SUM(COALESCE("Monthly Gas Volume", 0)) AS gas_mcf,
                   SUM(COALESCE("Monthly Water Volume", 0)) AS water_bbl
            FROM production
            WHERE "Production Date" IS NOT NULL
            GROUP BY 1 ORDER BY 1
            """,
        )
        annual_by_year = {int(row["period"]): row for row in annual_rows}
        first_year = min(annual_by_year) if annual_by_year else None
        last_year = max(annual_by_year) if annual_by_year else None
        annual: list[dict[str, Any]] = []
        producing_by_year: list[dict[str, Any]] = []
        missing_years: list[int] = []

        producing_rows = {
            int(row["period"]): int(row["well_count"] or 0)
            for row in _rows(
                connection,
                """
                SELECT YEAR("Production Date") AS period,
                       COUNT(DISTINCT NULLIF(TRIM("Api Well Number"), ''))
                           AS well_count
                FROM production
                WHERE "Production Date" IS NOT NULL
                  AND (COALESCE("Monthly Oil Volume", 0) > 0
                       OR COALESCE("Monthly Gas Volume", 0) > 0
                       OR COALESCE("Monthly Water Volume", 0) > 0)
                GROUP BY 1
                """,
            )
        }
        if first_year is not None and last_year is not None:
            for year in range(first_year, last_year + 1):
                row = annual_by_year.get(year)
                if row is None:
                    status = "missing"
                    missing_years.append(year)
                else:
                    status = "complete" if int(row["month_count"] or 0) == 12 else "partial"
                annual.append(
                    {
                        "period": year,
                        "oil_bbl": int(row["oil_bbl"] or 0) if row else None,
                        "gas_mcf": int(row["gas_mcf"] or 0) if row else None,
                        "water_bbl": int(row["water_bbl"] or 0) if row else None,
                        "coverage_status": status,
                    }
                )
                producing_by_year.append(
                    {
                        "period": year,
                        "well_count": producing_rows.get(year) if row else None,
                        "coverage_status": status,
                    }
                )

        operator_rows = _rows(
            connection,
            """
            SELECT COALESCE(NULLIF(TRIM("Operator Name"), ''), 'Not reported')
                       AS operator,
                   SUM(COALESCE("Monthly Oil Volume", 0)) AS all_oil,
                   SUM(COALESCE("Monthly Gas Volume", 0)) AS all_gas,
                   SUM(COALESCE("Monthly Water Volume", 0)) AS all_water,
                   SUM(COALESCE("Monthly Oil Volume", 0))
                       FILTER (WHERE YEAR("Production Date") = ?) AS latest_oil,
                   SUM(COALESCE("Monthly Gas Volume", 0))
                       FILTER (WHERE YEAR("Production Date") = ?) AS latest_gas,
                   SUM(COALESCE("Monthly Water Volume", 0))
                       FILTER (WHERE YEAR("Production Date") = ?) AS latest_water
            FROM production
            GROUP BY 1
            """,
            [latest_complete_year, latest_complete_year, latest_complete_year],
        )

        def ranking(prefix: str, metric: str) -> list[dict[str, Any]]:
            field = f"{prefix}_{metric}"
            ordered = sorted(
                operator_rows,
                key=lambda row: (-(float(row[field] or 0)), str(row["operator"])),
            )[:12]
            return [
                {
                    "rank": rank,
                    "label": row["operator"],
                    "value": int(row[field] or 0),
                }
                for rank, row in enumerate(ordered, start=1)
            ]

        warnings: list[str] = []
        if missing_years:
            years = ", ".join(str(year) for year in missing_years)
            warnings.append(
                f"Production source has no reported rows for {years}; gaps are not zeros."
            )
        if annual and annual[-1]["coverage_status"] == "partial":
            warnings.append(
                "Latest production year is partial through the latest reported month."
            )

        return {
            "annual": annual,
            "rankings": {
                "latest_complete": {
                    "oil": ranking("latest", "oil"),
                    "gas": ranking("latest", "gas"),
                    "water": ranking("latest", "water"),
                },
                "all_time": {
                    "oil": ranking("all", "oil"),
                    "gas": ranking("all", "gas"),
                    "water": ranking("all", "water"),
                },
            },
            "producing_wells_by_year": producing_by_year,
        }, warnings

    def _pipelines(
        self,
        connection: duckdb.DuckDBPyConnection,
    ) -> dict[str, Any]:
        operator_rows = _rows(
            connection,
            """
            SELECT COALESCE(operator_name, 'Not reported') AS operator,
                   SUM(COALESCE(segment_length_ft, 0)) * 0.0003048 AS all_km,
                   SUM(COALESCE(segment_length_ft, 0))
                       FILTER (WHERE status_code = 'ACT') * 0.0003048 AS active_km
            FROM dashboard_pipeline_segments
            GROUP BY 1
            """,
        )

        def ranking(field: str) -> list[dict[str, Any]]:
            ordered = sorted(
                operator_rows,
                key=lambda row: (-(float(row[field] or 0)), str(row["operator"])),
            )[:12]
            return [
                {
                    "rank": rank,
                    "label": row["operator"],
                    "value": round(float(row[field] or 0), 3),
                }
                for rank, row in enumerate(ordered, start=1)
            ]

        composition = [
            {
                "status": row["status"],
                "product": row["product"],
                "length_km": round(float(row["length_km"] or 0), 3),
            }
            for row in _rows(
                connection,
                """
                SELECT COALESCE(status_code, 'Not reported') AS status,
                       COALESCE(product_code, 'Not reported') AS product,
                       SUM(COALESCE(segment_length_ft, 0)) * 0.0003048 AS length_km
                FROM dashboard_pipeline_segments
                GROUP BY 1, 2
                HAVING SUM(COALESCE(segment_length_ft, 0)) > 0
                ORDER BY 1, length_km DESC, 2
                """,
            )
        ]
        return {
            "operator_rankings": {
                "active": ranking("active_km"),
                "all": ranking("all_km"),
            },
            "status_product": composition,
        }

    def _platforms(
        self,
        connection: duckdb.DuckDBPyConnection,
    ) -> dict[str, Any]:
        rows = _rows(
            connection,
            """
            WITH base AS (
                SELECT CONCAT(TRIM(COMPLEX_ID_NUM), ':', TRIM(STRUCTURE_NUMBER))
                           AS structure_key,
                       TRY_STRPTIME(TRIM(INSTALL_DATE), '%m/%d/%Y') AS install_date,
                       REMOVAL_DATE AS removal_date
                FROM structures
            ), events AS (
                SELECT YEAR(install_date) AS period,
                       structure_key, 'installed' AS event_type
                FROM base WHERE install_date IS NOT NULL
                UNION ALL
                SELECT YEAR(removal_date),
                       structure_key, 'removed'
                FROM base WHERE removal_date IS NOT NULL
            )
            SELECT period,
                   COUNT(DISTINCT structure_key)
                       FILTER (WHERE event_type = 'installed') AS installed_count,
                   COUNT(DISTINCT structure_key)
                       FILTER (WHERE event_type = 'removed') AS removed_count
            FROM events GROUP BY 1 ORDER BY 1
            """,
        )
        current_year = datetime.now(timezone.utc).year
        return {
            "by_year": [
                {
                    "period": int(row["period"]),
                    "installed_count": int(row["installed_count"] or 0),
                    "removed_count": int(row["removed_count"] or 0),
                    "coverage_status": (
                        "partial" if int(row["period"]) == current_year else "complete"
                    ),
                }
                for row in rows
            ]
        }

    def _applications(
        self,
        connection: duckdb.DuckDBPyConnection,
    ) -> dict[str, Any]:
        apd_rows = {
            int(row["period"]): int(row["application_count"] or 0)
            for row in _rows(
                connection,
                """
                SELECT YEAR(APD_STATUS_DT) AS period,
                       COUNT(DISTINCT NULLIF(TRIM(SN_APD), '')) AS application_count
                FROM apd WHERE APD_STATUS_DT IS NOT NULL
                GROUP BY 1
                """,
            )
        }
        apm_rows = {
            int(row["period"]): int(row["application_count"] or 0)
            for row in _rows(
                connection,
                """
                SELECT YEAR(application_status_date) AS period,
                       COUNT(DISTINCT NULLIF(TRIM(application_id), ''))
                           AS application_count
                FROM apm WHERE application_status_date IS NOT NULL
                GROUP BY 1
                """,
            )
        }
        mix_rows = {
            int(row["period"]): row
            for row in _rows(
                connection,
                """
                SELECT YEAR(application_status_date) AS period,
                       COUNT(DISTINCT application_id)
                           FILTER (WHERE operation_code = 'ABANDON') AS abandon_count,
                       COUNT(DISTINCT application_id)
                           FILTER (WHERE operation_code = 'COMP') AS completion_count,
                       COUNT(DISTINCT application_id)
                           FILTER (WHERE operation_code = 'WORKOVER') AS workover_count,
                       COUNT(DISTINCT application_id)
                           FILTER (WHERE operation_code = 'ENHANCE') AS enhance_count,
                       COUNT(DISTINCT application_id)
                           FILTER (WHERE operation_code = 'INFORM') AS inform_count,
                       COUNT(DISTINCT application_id)
                           FILTER (WHERE operation_code = 'UTIL') AS utility_count,
                       COUNT(DISTINCT application_id)
                           FILTER (WHERE operation_code IS NULL OR operation_code NOT IN
                               ('ABANDON', 'COMP', 'WORKOVER', 'ENHANCE', 'INFORM', 'UTIL'))
                           AS other_count
                FROM apm
                WHERE application_status_date IS NOT NULL
                GROUP BY 1
                """,
            )
        }
        years = sorted(set(apd_rows) | set(apm_rows))
        if years:
            years = list(range(years[0], years[-1] + 1))
        current_year = datetime.now(timezone.utc).year
        annual = [
            {
                "period": year,
                "apd_count": apd_rows.get(year, 0),
                "apm_count": apm_rows.get(year, 0),
                "coverage_status": "partial" if year == current_year else "complete",
            }
            for year in years
        ]
        mix = []
        for year in sorted(mix_rows):
            row = mix_rows[year]
            mix.append(
                {
                    "period": year,
                    "abandon_count": int(row["abandon_count"] or 0),
                    "completion_count": int(row["completion_count"] or 0),
                    "workover_count": int(row["workover_count"] or 0),
                    "enhance_count": int(row["enhance_count"] or 0),
                    "inform_count": int(row["inform_count"] or 0),
                    "utility_count": int(row["utility_count"] or 0),
                    "other_count": int(row["other_count"] or 0),
                    "coverage_status": "partial" if year == current_year else "complete",
                }
            )
        return {"annual": annual, "apm_operation_mix": mix}

    def _decommissioning(
        self,
        connection: duckdb.DuckDBPyConnection,
    ) -> dict[str, Any]:
        rows = _rows(
            connection,
            """
            SELECT TYPE AS source_type,
                   SUM(COALESCE(CNT, 0)) AS asset_count,
                   SUM(COALESCE(P50_COST, 0)) AS p50_usd,
                   SUM(COALESCE(P70_COST, 0)) AS p70_usd,
                   SUM(COALESCE(P90_COST, 0)) AS p90_usd,
                   SUM(COALESCE(DTR_COST, 0)) AS deterministic_usd
            FROM decom_totals
            GROUP BY 1
            """,
        )
        type_map = {
            "Wells Decom Cost": ("well_abandonment", "installed"),
            "Wells (Proposed) Decom Cost": ("well_abandonment", "proposed"),
            "Pipelines Decom Cost": ("pipeline_decommissioning", "installed"),
            "Pipelines (Proposed) Decom Cost": (
                "pipeline_decommissioning",
                "proposed",
            ),
            "Platforms Decom Cost": ("platform_removal", "installed"),
            "Platforms (Proposed) Decom Cost": ("platform_removal", "proposed"),
            "Platforms Site Clear Cost": ("platform_site_clearance", "installed"),
            "Platforms (Proposed) Site Clear Cost": (
                "platform_site_clearance",
                "proposed",
            ),
        }
        mapped = [
            (row, type_map[row["source_type"]])
            for row in rows
            if row["source_type"] in type_map
        ]
        obligations = [
            {
                "asset_type": label,
                "status": status,
                "asset_count": int(row["asset_count"] or 0),
            }
            for row, (label, status) in mapped
            if label != "platform_site_clearance"
        ]
        ranges: dict[str, dict[str, Any]] = {}
        for row, (label, _status) in mapped:
            target = ranges.setdefault(
                label,
                {
                    "asset_type": label,
                    "asset_count": 0,
                    "p50_usd": 0,
                    "p70_usd": 0,
                    "p90_usd": 0,
                    "deterministic_usd": 0,
                },
            )
            for field in (
                "asset_count",
                "p50_usd",
                "p70_usd",
                "p90_usd",
                "deterministic_usd",
            ):
                target[field] += int(row[field] or 0)
        return {
            "obligations": obligations,
            "cost_ranges": list(ranges.values()),
            "disclaimer_code": "planning_estimate_not_liability",
        }


DASHBOARD_SECTIONS = (
    "all",
    "overview",
    "wells",
    "production",
    "pipelines",
    "platforms",
    "applications",
    "decommissioning",
)


def dashboard(
    data_dir: Path,
    section: str = "all",
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Return source-backed dashboard aggregates for the requested section."""
    normalized_section = section.strip().lower()
    if normalized_section not in DASHBOARD_SECTIONS:
        raise ValueError(
            "Unknown dashboard section "
            + repr(section)
            + ". Use one of: "
            + ", ".join(DASHBOARD_SECTIONS)
        )

    repository = DashboardRepository(Path(data_dir))
    data, coverage, warnings = repository.query()
    result: dict[str, Any] = {
        "section": normalized_section,
        "snapshot": data["snapshot"],
        "provenance": {
            "dataset": "Processed dashboard Parquet datasets",
            "source_family": (
                "BSEE wells, production, infrastructure, and approvals"
            ),
            "pipeline_completed_at": repository.modified_at(),
            "join_identifier": (
                "Source dataset identifiers; pipeline segments use segment_number"
            ),
            "units": {
                "depth": "ft",
                "pipeline_length": "km",
                "oil_and_water": "bbl",
                "gas": "Mcf",
                "decommissioning_cost": "USD",
            },
            "derived_fields": {
                "Gulf borehole scope": "REGION_CODE = 'G'",
                "producing_well": "Positive oil, gas, or water production",
                "deepwater": "Water depth of at least 1,000 ft",
                "pipeline_segment": "One physical segment per segment_number",
            },
        },
    }
    selected = (
        (
            "overview",
            "wells",
            "production",
            "pipelines",
            "platforms",
            "applications",
            "decommissioning",
        )
        if normalized_section == "all"
        else (normalized_section,)
    )
    result.update({name: data[name] for name in selected})
    return result, coverage, warnings
