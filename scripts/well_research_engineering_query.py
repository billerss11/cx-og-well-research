"""Numerical selections, aggregates and text discovery over one release."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from well_research_engineering_catalog import ANALYSES, ANNUAL_SERIES, PRESSURE_RECORD_COUNTS


@dataclass(frozen=True)
class Report:
    path: Path
    output: dict[str, Any]
    lookup_path: Path | None


class EngineeringPublicationIncomplete(RuntimeError):
    """A query needs fields or supporting files absent from the publication."""


APPLICATION_DETAILS_COLUMN = "_application_details"

# Both queries alias their input records as applications.
APPLICATION_METRICS = {
    "application_count": "COUNT(DISTINCT applications.application_id)",
    "api_count": "COUNT(DISTINCT applications.api)",
    "resubmitted_application_count": (
        "COUNT(DISTINCT applications.application_id) FILTER (WHERE applications.resubmittal_count > 0)"
    ),
    "resubmittal_count": "SUM(applications.resubmittal_count)::BIGINT",
    "first_submitted_date": "MIN(applications.submitted_date)",
    "last_submitted_date": "MAX(applications.submitted_date)",
    "well_apis": "STRING_AGG(DISTINCT applications.api, ', ' ORDER BY applications.api)",
    "application_ids": (
        "STRING_AGG(DISTINCT applications.application_id, ', ' ORDER BY applications.application_id)"
    ),
    "median_days_to_status": (
        "MEDIAN(DATE_DIFF('day', applications.submitted_date, applications.application_status_date)) "
        "FILTER (WHERE applications.application_status_date >= applications.submitted_date)"
    ),
}
APPLICATION_AGGREGATES = ",\n    ".join(
    f"{expression} AS {column}" for column, expression in APPLICATION_METRICS.items()
)


# Missing limits are open ends, not zero. For example, "< 10" contradicts
# ">= 10", but "< 20" alone cannot settle the same question.
_LOW = """CASE WHEN qualifier IN ('equal', 'range', 'greater_than', 'at_least')
          THEN value END"""
_HIGH = """CASE WHEN qualifier = 'range' THEN value_high
           WHEN qualifier IN ('equal', 'less_than', 'at_most') THEN value END"""


def _predicate(operator: str) -> str:
    above = f"({_LOW} > ? OR ({_LOW} = ? AND qualifier = 'greater_than'))"
    below = f"({_HIGH} < ? OR ({_HIGH} = ? AND qualifier = 'less_than'))"
    if operator == "gte":
        matches, excludes = f"{_LOW} >= ?", below
    elif operator == "lte":
        matches, excludes = f"{_HIGH} <= ?", above
    else:
        matches, excludes = f"{_LOW} = ? AND {_HIGH} = ?", f"{above} OR {below}"
    return f"CASE WHEN {matches} THEN true WHEN {excludes} THEN false END"


def chemistry_filters(filters: list[str], sort: str) -> tuple[list[str], str, list[float]]:
    """Return ordinary filters plus a three-valued threshold test and its bindings."""
    ordinary: list[str] = []
    tests: list[str] = []
    values: list[float] = []
    lower, upper = -math.inf, math.inf
    needs_units = sort in ("value", "value_high")
    for rule in filters:
        parts = rule.split(":", 2)
        if len(parts) != 3 or parts[0] not in ("value", "value_high") or parts[1] not in ("gte", "lte", "eq"):
            ordinary.append(rule)
            continue
        needs_units = True
        if parts[0] == "value_high":
            ordinary.append(rule)  # An explicit range endpoint, not the reported measurement.
            continue
        number = float(parts[2])
        if len(parts[2]) > 256 or not math.isfinite(number):
            raise ValueError("Invalid chemistry threshold")
        if parts[1] in ("gte", "eq"):
            lower = max(lower, number)
        if parts[1] in ("lte", "eq"):
            upper = min(upper, number)
        if lower > upper:
            raise ValueError("Conflicting chemistry thresholds")
        test = _predicate(parts[1])
        tests.append(test)
        values.extend([number] * test.count("?"))

    if needs_units:
        for name in ("analyte", "unit"):
            if not any(rule.startswith(f"{name}:eq:") for rule in ordinary):
                raise ValueError("Choose an analyte and unit before comparing chemical values")
    return ordinary, " AND ".join(tests), values


def _column_type(field: pa.Field) -> str:
    if pa.types.is_boolean(field.type):
        return "boolean"
    if pa.types.is_date(field.type) or pa.types.is_timestamp(field.type):
        return "date"
    if pa.types.is_integer(field.type) or pa.types.is_floating(field.type) or pa.types.is_decimal(field.type):
        return "number"
    return "text"


MAX_WELL_LIST = 100
SERIES_TOPICS = {"drilling", "mud", "pressure"}


def _search_apis(topic: str, search: str, columns: dict[str, str]) -> list[str]:
    """Resolve entire lists only. A malformed list must not become a keyword."""
    text = search.strip()
    if "api" in columns or "well_apis" in columns:
        parts = re.split(r"[,，\s]+", text)
        valid = [bool(re.fullmatch(r"[0-9]{12}", part)) for part in parts]
        if all(valid):
            apis = list(dict.fromkeys(parts))
            if len(apis) > MAX_WELL_LIST:
                raise ValueError("Too many API well numbers")
            return apis
        # Do not match entire operation groups for an incomplete API number.
        if topic == "operations" and re.fullmatch(r"[0-9]{10,}", text):
            raise ValueError("Select a complete API well number")
        if len(parts) > 1 and (re.fullmatch(r"[0-9,，\s]+", text) or any(valid)):
            raise ValueError("Invalid API well list")
    if len(text) > 256:
        raise ValueError("Search keyword exceeds 256 characters")
    return []


def _conditions(
    columns: dict[str, str], search: str, filters: list[str], identifiers: list[str], boreholes: Path | None,
) -> tuple[str, list[Any]]:
    clauses = []
    values: list[Any] = []
    field_codes = _source_field_codes(columns)
    if search.strip():
        keywords = search.strip()
        if identifiers:
            if "well_apis" in columns:
                clauses.append("list_has_any(string_split(well_apis, ', '), ?)")
            else:
                clauses.append("api IN (SELECT unnest(?))")
            values.append(identifiers)
        else:
            text_fields = [
                f'"{key}"' for key, kind in columns.items()
                if kind == "text" or key in ("year", "sand_id", "sand_id_a", "sand_id_b")
            ]
            matches = [f"contains(lower(concat_ws(' ', {', '.join(text_fields)})), lower(?))"]
            values.append(keywords)
            if boreholes and "field" in columns:
                aliases = """SELECT BOTM_FLD_NAME_CD FROM read_parquet(?)
                             WHERE contains(lower("OPERATOR FIELD"), lower(?))"""
                matches.append(f"list_has_any({field_codes}, ARRAY({aliases}))" if field_codes
                               else f"field IN ({aliases})")
                values.extend([str(boreholes), keywords])
            if boreholes and ("api" in columns or "well_apis" in columns):
                names = """SELECT API_WELL_NUMBER FROM read_parquet(?)
                           WHERE contains(lower(trim(concat_ws(' ', WELL_NAME, WELL_NAME_SUFFIX))), lower(?))"""
                if "api" in columns:
                    matches.append(f"api IN ({names})")
                else:
                    matches.append(f"list_has_any(string_split(well_apis, ', '), ARRAY({names}))")
                values.extend([str(boreholes), keywords])
            clauses.append("(" + " OR ".join(matches) + ")")
    for item in filters:
        parts = item.split(":", 2)
        if len(parts) != 3 or parts[0] not in columns:
            raise ValueError("Unknown filter")
        key, operation, value = parts
        name = f'"{key}"'
        kind = columns[key]
        if operation in ("empty", "filled"):
            clauses.append(f"{name} IS NULL" if operation == "empty" else f"{name} IS NOT NULL")
            continue
        if not value.strip() or len(value) > 256:
            raise ValueError("Invalid filter value")
        if operation == "contains" and kind == "text":
            if key == "tool_codes":
                clauses.append(f"list_contains(string_split(lower({name}), ', '), lower(trim(?)))")
            else:
                clauses.append(f"contains(lower({name}), lower(?))")
            values.append(value)
        elif kind == "text" and operation == "eq":
            if key == "field" and field_codes:
                clauses.append(f"list_contains(list_transform({field_codes}, v -> lower(v)), lower(?))")
            elif key in ("production_field", "atlas_field"):
                clauses.append(f"list_contains(string_split(lower({name}), ', '), lower(?))")
            else:
                clauses.append(f"lower({name}) = lower(?)")
            values.append(value)
        elif kind == "boolean" and operation == "eq" and value in ("true", "false"):
            clauses.append(f"{name} = ?")
            values.append(value == "true")
        elif kind in ("number", "date") and operation in ("eq", "gte", "lte"):
            comparison = {"eq": "=", "gte": ">=", "lte": "<="}[operation]
            clauses.append(f"{name} {comparison} ?")
            if kind == "date":
                values.append(date.fromisoformat(value))
            else:
                number = float(value)
                if not math.isfinite(number):
                    raise ValueError("Expected a finite number")
                values.append(number)
        else:
            raise ValueError("Invalid filter operator")
    return " AND ".join(clauses) or "true", values


def _rows(cursor: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _pressure_phase_summary(connection: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    return _rows(connection.execute(f"""
        SELECT phase, {PRESSURE_RECORD_COUNTS},
            max(bore_in) FILTER (WHERE bop_or_ram) AS max_bore_in,
            max(wellhead_rating_psi) AS max_wellhead_rating_psi,
            max(working_rating_psi) FILTER (WHERE bop_or_ram) AS max_working_rating_psi,
            max(CASE WHEN equipment_code = 'ANNULAR' THEN working_rating_psi ELSE annular_rating_psi END)
                AS max_annular_rating_psi,
            max(ram_test_psi) AS max_ram_test_psi, max(annular_test_psi) AS max_annular_test_psi
        FROM (SELECT *, equipment_code IN ('BOP', 'RAMSTACK') AS bop_or_ram FROM results)
        GROUP BY phase ORDER BY CASE phase WHEN 'drilling' THEN 1 WHEN 'completion' THEN 2
            WHEN 'workover' THEN 3 WHEN 'other' THEN 4 ELSE 5 END
    """))


def _choices(connection: duckdb.DuckDBPyConnection, columns: dict[str, str]) -> dict[str, list[str]]:
    choices = {}
    for column, kind in columns.items():
        if kind == "text" and (column.endswith("_status") or column in (
            "coverage", "suboperation_code", "operation_code", "water_depth_band",
            "history_coverage", "activity_code", "lease_role", "war_match_scope",
            "equipment_type", "assignment_type_code", "casing_type", "plan_type_code",
            "play", "reservoir_type", "drive_code", "test_type", "test_method", "product",
            "report_vintage", "source_type", "analyte", "unit", "qualifier", "fluid_context",
            "evidence_class", "source_field", "source_date_basis", "phase", "event_type",
            "equipment_code", "permit_type", "method", "assignment", "status", "interval_type", "classification",
        )):
            values = connection.execute(
                f'SELECT DISTINCT "{column}" FROM results WHERE "{column}" IS NOT NULL '
                "ORDER BY 1 LIMIT 61"
            ).fetchall()
            if 0 < len(values) <= 60:
                choices[column] = [item[0] for item in values]
    return choices


SUGGESTION_FIELDS = (
    "operator_name", "field_code", "lease", "structure_name", "segment_number",
    "assignor_name", "assignee_name", "fmp_number", "plan_id", "area_block",
    "company_number", "reservoir_name", "document_id", "reported_api",
    "sand", "sand_name", "analyte", "source_id", "operator_number",
)


def _source_field_codes(columns) -> str | None:
    # A changed field or conflicting production/Atlas codes retain both search paths.
    names = [key for key in ("field", "prior_field", "current_field", "production_field", "atlas_field")
             if key in columns]
    if len(names) > 1:
        return f"string_split(concat_ws(', ', {', '.join(names)}), ', ')"
    return None


def _suggestion_queries(columns: set[str], wells_only: bool) -> list[str]:
    """Return only values that can be selected in the current analysis."""
    queries = []
    if "api" in columns:
        # A name is not unique. Resolve it to the API, keeping field and operator
        # from the report so historical operators retain their original names.
        well_name = "s.well_name" if "well_name" in columns else "NULL"
        field = "s.field" if "field" in columns else "NULL"
        operator = "s.operator_name" if "operator_name" in columns else "NULL"
        queries.append(f"""
            SELECT 'api' AS kind, s.api AS value,
                concat_ws(' · ', coalesce(b.name, {well_name}), {field}, {operator}) AS detail,
                least(hit(s.api), hit(b.name), hit({well_name})) AS priority
            FROM scope s LEFT JOIN boreholes b ON b.api = s.api
            WHERE regexp_full_match(s.api, '[0-9]{{12}}') AND priority < 3
            QUALIFY row_number() OVER (PARTITION BY s.api ORDER BY priority, detail) = 1
        """)
    if wells_only:
        return queries
    if "field" in columns:
        codes = _source_field_codes(columns)
        field_scope = f"(SELECT DISTINCT unnest({codes}) AS field FROM scope)" if codes else "scope"
        queries.append(f"""
            SELECT DISTINCT 'field' AS kind, s.field AS value, b.nickname AS detail,
                least(hit(s.field), hit(b.nickname)) AS priority
            FROM {field_scope} s LEFT JOIN (
                SELECT field_code, min(nickname) AS nickname FROM boreholes GROUP BY field_code
            ) b ON b.field_code = s.field
            WHERE s.field IS NOT NULL AND priority < 3
        """)
    # Identifiers are a fixed allowlist, never supplied by the browser.
    for key in SUGGESTION_FIELDS:
        if key in columns:
            distinct_code = key == "field_code" and "field" in columns
            condition = " AND field_code IS DISTINCT FROM field" if distinct_code else ""
            if key == "reported_api":
                # Some unlinked scans carry 12 digits too. Only the borehole join proves a link.
                condition = " AND api IS NULL"
            queries.append(f"""
                SELECT DISTINCT '{key}' AS kind, "{key}" AS value, NULL AS detail,
                    hit("{key}") AS priority FROM scope WHERE priority < 3{condition}
            """)
    return queries


def _series(
    connection: duckdb.DuckDBPyConnection, topic: str, series_apis: list[str] | None = None,
) -> list[dict[str, Any]]:
    scope = " AND api IN (SELECT unnest(?))" if series_apis else ""
    params = [series_apis] if series_apis else []
    if topic in ("drilling", "mud"):
        valid = "observation_status = 'usable'" if topic == "mud" else "depth_status = 'usable'"
        return _rows(connection.execute(f"""
            WITH points AS (
                SELECT api, series_start, report_end, days_from_first_report, measured_depth_ft,
                    true_vertical_depth_ft, mud_weight_ppg
                FROM results WHERE {valid}{scope}
            ), series AS (
                SELECT api, series_start FROM points GROUP BY api, series_start
                ORDER BY row_number() OVER (
                    PARTITION BY api ORDER BY count(*) >= 2 DESC, max(report_end) DESC
                ), max(report_end) DESC, api LIMIT 6
            )
            SELECT * FROM points SEMI JOIN series USING (api, series_start) ORDER BY api, report_end
        """, params))
    if topic == "pressure":
        return _rows(connection.execute(f"""
            WITH points AS (
                SELECT api, field, lease, reservoir_name, completion_name, comparison_tvd_ft,
                    test_date, pressure_at_depth_source, oil_bbl, gas_mcf
                FROM results WHERE pressure_at_depth_source IS NOT NULL{scope}
            ), series AS (
                SELECT api, field, lease, reservoir_name, completion_name FROM points
                GROUP BY api, field, lease, reservoir_name, completion_name
                ORDER BY row_number() OVER (
                    PARTITION BY api ORDER BY count(*) >= 2 DESC, max(test_date) DESC,
                        field, lease, reservoir_name, completion_name
                ), max(test_date) DESC,
                    api, field, lease, reservoir_name, completion_name LIMIT 6
            )
            SELECT * FROM points SEMI JOIN series USING (api, field, lease, reservoir_name, completion_name)
            ORDER BY api, test_date
        """, params))
    return []


def _scoped_operations_source() -> str:
    replacements = ", ".join(f"scoped.{column} AS {column}" for column in APPLICATION_METRICS)
    return f"""
        (
            SELECT stored.* REPLACE ({replacements})
            FROM (
                SELECT *, ?::VARCHAR[] AS selected_apis
                FROM read_parquet(?, file_row_number=true)
                WHERE list_has_any(string_split(well_apis, ', '), selected_apis)
            ) AS stored
            CROSS JOIN LATERAL (
                SELECT {APPLICATION_AGGREGATES}
                FROM UNNEST(stored.{APPLICATION_DETAILS_COLUMN}) AS detail(applications)
                WHERE list_contains(stored.selected_apis, applications.api)
                HAVING count(*) > 0
            ) AS scoped
        )
    """


class EngineeringQuery:
    """One request uses one versioned Parquet, including statistics and curves."""

    def __init__(
        self, topic: str, artifact: Report, search: str, filters: list[str],
        sort: str | None, descending: bool,
        *, chemistry_review: bool = False, apis: list[str] | None = None,
    ):
        self.topic = topic
        self.analysis = ANALYSES[topic]
        self.artifact = artifact
        schema = pq.read_schema(artifact.path)
        self.columns = {
            field.name: _column_type(field) for field in schema
            if field.name != APPLICATION_DETAILS_COLUMN
        }
        self.legacy = "definition_version" not in artifact.output
        self.sort = sort or self.analysis.sort
        if self.legacy and not sort and topic == "sands" and "permeability_md" not in self.columns:
            self.sort = "api"
        if self.sort not in self.columns:
            raise ValueError("Unknown sort column")
        self.apis = apis if apis is not None else _search_apis(topic, search, self.columns)
        if apis and not {"api", "well_apis"}.intersection(self.columns):
            raise ValueError(f"{topic.replace('_', '-')} has no API well number filter")
        if apis:
            search = ",".join(apis)
        self.boreholes = artifact.lookup_path
        # Exact IDs, column filters and unfiltered reports do not need the name lookup.
        if (
            search.strip() and not self.apis and self.boreholes is None
            and "definition_version" in artifact.output
            and {"api", "well_apis", "field"}.intersection(self.columns)
        ):
            raise EngineeringPublicationIncomplete("The engineering well-name lookup needs a rebuild")
        source = "read_parquet(?, file_row_number=true)"
        source_values: list[Any] = [str(artifact.path)]
        if topic == "operations" and self.apis:
            if APPLICATION_DETAILS_COLUMN not in schema.names:
                raise EngineeringPublicationIncomplete(
                    "Exact well filtering for Operations is unavailable for this publication"
                )
            source = _scoped_operations_source()
            source_values.insert(0, self.apis)
            search = ""
        threshold, bindings = "", []
        if topic == "chemistry":
            filters, threshold, bindings = chemistry_filters(filters, self.sort)
        if chemistry_review and not threshold:
            raise ValueError("No chemistry threshold to review")
        condition, values = _conditions(self.columns, search, filters, self.apis, self.boreholes)
        public_columns = ", ".join(f'"{column}"' for column in self.columns)
        self.selection = f"""
            SELECT {public_columns}, file_row_number FROM {source} WHERE {condition}
        """
        self.values = source_values + values
        self.evaluated = ""
        if threshold:
            self.evaluated = f"SELECT *, ({threshold}) AS threshold_match FROM ({self.selection})"
            self.values = bindings + self.values
            match = "NULL" if chemistry_review else "TRUE"
            self.selection = f"""
                SELECT * EXCLUDE (threshold_match) FROM ({self.evaluated})
                WHERE threshold_match IS {match}
            """
        direction = "DESC" if descending else "ASC"
        sort_key = f'"{self.sort}"'
        if pa.types.is_floating(schema.field(self.sort).type):
            sort_key = f"CASE WHEN {sort_key} = 0 THEN 0 ELSE {sort_key} END"
        zero_signs = [f'signbit("{field.name}")' for field in schema if pa.types.is_floating(field.type)]
        # Published rebuilds can store equal sort keys in a different physical order.
        ties = "file_row_number" if self.legacy else f"row({', '.join([public_columns, *zero_signs])}) ASC"
        self.order = f"ORDER BY {sort_key} {direction} NULLS LAST, {ties}"
        if self.legacy and not sort and topic == "sands" and {"api", "interval_code", "sand_id"} <= self.columns.keys():
            self.order = "ORDER BY api, interval_code, sand_id, file_row_number"

    def options(self) -> dict[str, Any]:
        with duckdb.connect(config={"threads": 2}) as connection:
            connection.read_parquet(str(self.artifact.path)).create_view("results")
            return {"columns": self.columns, "choices": _choices(connection, self.columns)}

    def suggestions(self, term: str, wells_only: bool = False) -> list[dict[str, str | None]]:
        if len(term.strip()) < 2:
            return []
        fields = {
            key for key in ("well_name", "field", "prior_field", "current_field",
                            "production_field", "atlas_field", *SUGGESTION_FIELDS)
            if self.columns.get(key) == "text"
        }
        projection = sorted(fields)
        if "well_apis" in self.columns:
            # Retain field suggestions for Atlas sands without a linked completion.
            projection.append("unnest(coalesce(string_split(well_apis, ', '), [NULL])) AS api")
            fields.add("api")
        elif "api" in self.columns:
            projection.append("api")
            fields.add("api")
        queries = _suggestion_queries(fields, wells_only)
        if not queries:
            return []
        with duckdb.connect(config={"threads": 2}) as connection:
            if self.boreholes and fields.intersection(("api", "field")):
                connection.execute("""
                    CREATE TEMP TABLE boreholes AS
                    SELECT API_WELL_NUMBER AS api,
                           nullif(trim(concat_ws(' ', WELL_NAME, WELL_NAME_SUFFIX)), '') AS name,
                           BOTM_FLD_NAME_CD AS field_code,
                           nullif(trim("OPERATOR FIELD"), '') AS nickname
                    FROM read_parquet(?)
                """, [str(self.boreholes)])
            else:
                connection.execute("CREATE TEMP TABLE boreholes(api VARCHAR, name VARCHAR, field_code VARCHAR, nickname VARCHAR)")
            connection.execute("SET VARIABLE needle = lower(?)", [term.strip()])
            connection.execute("""
                CREATE MACRO hit(v) AS CASE
                    WHEN lower(v) = getvariable('needle') THEN 0
                    WHEN starts_with(lower(v), getvariable('needle')) THEN 1
                    WHEN contains(lower(v), getvariable('needle')) THEN 2
                    ELSE 3 END
            """)
            connection.execute(
                f"CREATE TEMP TABLE scope AS SELECT DISTINCT {', '.join(projection)} FROM ({self.selection})",
                self.values,
            )
            union = " UNION ALL ".join(queries)
            return _rows(connection.execute(f"""
                WITH candidates AS ({union}), unique_values AS (
                    SELECT * FROM candidates
                    QUALIFY row_number() OVER (
                        PARTITION BY lower(value), kind ORDER BY priority, value, detail
                    ) = 1
                )
                SELECT kind, value, detail FROM unique_values
                -- Preserve exact and prefix matches, interleaving types for
                -- abbreviations like BP that also occur in many well names.
                ORDER BY priority,
                    row_number() OVER (PARTITION BY priority, kind ORDER BY length(value), value),
                    CASE kind WHEN 'api' THEN 0 WHEN 'field' THEN 1
                    WHEN 'operator_name' THEN 2 ELSE 3 END, length(value), value, kind
                LIMIT 10
            """))

    def _matching_apis(
        self, connection: duckdb.DuckDBPyConnection, total: int, summary: dict[str, Any],
    ) -> list[str]:
        # Include every matching well across pages, never a sample of the first page.
        if self.topic == "history" and total <= MAX_WELL_LIST:
            return [row[0] for row in connection.execute(
                f"SELECT api FROM results {self.order}"
            ).fetchall() if row[0]]
        if self.topic in SERIES_TOPICS and 6 < summary.get("wells", 0) <= MAX_WELL_LIST:
            return [row[0] for row in connection.execute(
                "SELECT DISTINCT api FROM results WHERE api IS NOT NULL ORDER BY api"
            ).fetchall()]
        if not self.apis:
            return []
        if "well_apis" in self.columns:
            sql = "SELECT DISTINCT unnest(string_split(well_apis, ', ')) FROM results"
        else:
            sql = "SELECT DISTINCT api FROM results"
        matches = {row[0] for row in connection.execute(sql).fetchall()}
        return [api for api in self.apis if api in matches]

    def page(self, page: int, size: int, series_apis: list[str] | None = None) -> dict[str, Any]:
        with duckdb.connect(config={"threads": 2}) as connection:
            connection.execute("CREATE TEMP TABLE results AS " + self.selection, self.values)
            threshold_counts = None
            if self.evaluated:
                threshold_counts = _rows(connection.execute(f"""
                    SELECT count(*) FILTER (WHERE threshold_match) AS matches,
                           count(*) FILTER (WHERE threshold_match IS NULL) AS review
                    FROM ({self.evaluated})
                """, self.values))[0]
            try:
                summary = _rows(connection.execute(
                    f"SELECT count(*) AS total, {self.analysis.summary} FROM results"
                ))[0]
            except duckdb.BinderException:
                if not self.legacy:
                    raise
                summary = {"total": connection.execute("SELECT count(*) FROM results").fetchone()[0]}
            total = summary.pop("total")
            page = min(page, max(1, (total + size - 1) // size))
            rows = _rows(connection.execute(
                f"SELECT * EXCLUDE (file_row_number) FROM results {self.order} LIMIT ? OFFSET ?",
                [size, (page - 1) * size],
            ))
            annual = []
            if self.topic in ANNUAL_SERIES:
                year, quantity = ANNUAL_SERIES[self.topic]
                try:
                    annual = _rows(connection.execute(f"""
                        SELECT {year} AS year, {quantity} AS quantity
                        FROM results WHERE {year} IS NOT NULL GROUP BY 1 ORDER BY 1
                    """))
                except duckdb.BinderException:
                    if not self.legacy:
                        raise
            # Report totals always cover the full typed and keyword filter scope.
            well_count = summary.get("wells", 0)
            series = _series(connection, self.topic, series_apis) if (
                self.topic in SERIES_TOPICS and (well_count <= 6 or series_apis)
            ) else []
            return {
                "columns": self.columns, "rows": rows, "page": page, "page_size": size,
                "total_count": total, "summary": summary, "sort": self.sort,
                "choices": _choices(connection, self.columns), "annual": annual, "series": series,
                "matching_apis": self._matching_apis(connection, total, summary),
                "threshold_counts": threshold_counts,
                "phase_summary": _pressure_phase_summary(connection)
                if self.topic == "pressure_control" and well_count == 1 else None,
            }
