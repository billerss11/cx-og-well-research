"""Query immutable Engineering Events release artifacts with a pinned review overlay."""

from __future__ import annotations

import csv
import io
import json
import math
import re
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal

import duckdb
import pyarrow as pa
from pydantic import (
    BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, field_validator, model_validator,
)

from well_research_event_data import EventRelease


FlagMode = Literal["auto", "include", "exclude", "only"]
DATE_FLAGS = (
    "invalid_activity_date", "ambiguous_activity_date", "ambiguous_activity_year",
    "activity_date_out_of_period", "missing_report_window", "reversed_report_window",
)
FLAG_GROUPS = {
    "value_flags": ("conflict",),
    "date_flags": DATE_FLAGS,
    "duplicate_flags": ("possible_duplicate",),
}
QuantityReference = Literal["MD", "TVD", "BML", "gauge", "absolute", "unspecified"]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]
API = Annotated[str, Field(pattern=r"^[0-9]{12}$")]
Scalar = Annotated[StrictStr, Field(max_length=4096)] | StrictInt | StrictFloat | StrictBool
NUMERIC = {"number", "quantity"}
QUANTITY_REFERENCES = {
    "depth": {"MD", "TVD", "BML", "unspecified"},
    "pressure": {"gauge", "absolute", "unspecified"},
}
SORT_KEYS = {"api", "report_id", "activity_date", "report_start", "report_end", "operator", "rig"}
REVIEW_COLUMNS = ("occurrence_id", "decision", "reason", "revision", "created_at")
ROW_COLUMNS = (
    "occurrence_id", "api", "report_id", "report_start", "report_end", "operator", "rig",
    "activity_date", "date_basis", "status", "start", "end", "excerpt_start", "excerpt",
    "conflict_group", "decision",
)
JSON_COLUMNS = {"fields_json": "values", "rules_json": "rule_ids", "flags_json": "flags"}
PAYLOAD_SQL = ", ".join(f'"{column}"' for column in (*ROW_COLUMNS, *JSON_COLUMNS))
OBSERVATION_SQL = ", ".join(
    f'o."{column}"' for column in (*ROW_COLUMNS, *JSON_COLUMNS, "report_digest", "review_key")
    if column not in {"report_start", "report_end", "operator", "rig", "decision"}
)
PENDING_SQL = "(decision = 'needs_review' OR (decision = 'unreviewed' AND json_array_length(flags_json) > 0))"
REVIEW_SCOPES = {
    "default": f"(decision = 'accepted' OR (decision = 'unreviewed' AND NOT {PENDING_SQL}))",
    "needs_review": PENDING_SQL,
    "accepted": "decision = 'accepted'",
    "rejected": "decision = 'rejected'",
    "unreviewed": "decision = 'unreviewed'",
    "all": "TRUE",
}
THRESHOLD_SCOPES = {"meets": "TRUE", "fails": "FALSE", "indeterminate": "NULL"}


class EventFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    field: Identifier
    op: Literal["eq", "contains", "gte", "lte", "empty", "filled"]
    value: Scalar | None = None
    unit: Identifier | None = None
    reference: Identifier | None = None


class EventQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: Identifier
    apis: Annotated[list[API], Field(max_length=100)] = Field(default_factory=list)
    operator: Annotated[str, Field(max_length=256)] = ""
    rig: Annotated[str, Field(max_length=256)] = ""
    date_basis: Literal["activity", "report"] = "activity"
    date_from: str | None = None
    date_to: str | None = None
    filters: Annotated[list[EventFilter], Field(max_length=100)] = Field(default_factory=list)
    references: Annotated[dict[Identifier, QuantityReference], Field(max_length=32)] = Field(default_factory=dict)
    review: Literal["default", "all", "needs_review", "rejected", "accepted", "unreviewed"] = "default"
    value_flags: FlagMode = "auto"
    date_flags: FlagMode | Literal["dated"] = "auto"
    duplicate_flags: FlagMode = "auto"
    threshold: Literal["meets", "fails", "indeterminate"] | None = None
    sort: Identifier = "activity_date"
    descending: StrictBool = True
    page: Annotated[StrictInt, Field(ge=1, le=2_147_483_647)] = 1
    page_size: Literal[25, 50, 100] = 25

    @field_validator("date_from", "date_to", mode="before")
    @classmethod
    def check_date(cls, value):
        if value in (None, ""):
            return None
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("Enter a date in YYYY-MM-DD format")
        return date.fromisoformat(value).isoformat()

    @model_validator(mode="after")
    def check_dates(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("Start date is after the end date")
        return self


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _column(field: dict, suffix: str = "") -> str:
    return _quote("f_" + field["key"] + suffix)


def _rows(result, attributes=None) -> list[dict]:
    columns = [column[0] for column in result.description]
    return [dict(zip(columns, row)) for row in (result.fetchall() if attributes is None else attributes)]


def _quantity_context(field: dict, reference: str) -> tuple[str, list]:
    return (
        f"{_column(field, '__unit')} = ? AND coalesce({_column(field, '__reference')}, 'unspecified') = ?",
        [field["unit"], reference],
    )


def _threshold(filter_: EventFilter, field: dict, reference: str) -> tuple[str, list]:
    number = filter_.value
    if type(number) not in (float, int) or abs(number) > 1.7976931348623157e308 or not math.isfinite(number):
        raise ValueError("Numeric filter needs a finite number")
    if filter_.op not in ("gte", "lte", "eq"):
        raise ValueError("Invalid operator for a numeric field")

    column = _column(field)
    if field["kind"] == "number":
        operator = {"eq": "=", "gte": ">=", "lte": "<="}[filter_.op]
        if field.get("integer") and -(2**127) <= number < 2**127 and number == int(number):
            number = int(number)
        else:
            number = float(number)
        return f"{column} {operator} ?", [number]

    context, context_values = _quantity_context(field, reference)
    qualifier = _column(field, "__qualifier")
    low = f"CASE WHEN {qualifier} IN ('equal', 'range', 'greater_than', 'at_least') THEN {column} END"
    high = f"""CASE WHEN {qualifier} = 'range' THEN {_column(field, "__high")}
                 WHEN {qualifier} IN ('equal', 'less_than', 'at_most') THEN {column} END"""
    above = f"({low} > ? OR ({low} = ? AND {qualifier} = 'greater_than'))"
    below = f"({high} < ? OR ({high} = ? AND {qualifier} = 'less_than'))"
    if filter_.op == "gte":
        matches, excludes = f"{low} >= ?", below
    elif filter_.op == "lte":
        matches, excludes = f"{high} <= ?", above
    else:
        matches, excludes = f"{low} = ? AND {high} = ?", f"{above} OR {below}"
    sql = f"CASE WHEN {context} THEN CASE WHEN {matches} THEN true WHEN {excludes} THEN false END END"
    return sql, context_values + [float(number)] * (matches.count("?") + excludes.count("?"))


def _filter_context(filter_: EventFilter, field: dict, reference: str) -> None:
    if filter_.unit is not None and filter_.unit != field.get("unit"):
        raise ValueError("Filter unit differs from the field's canonical unit")
    if filter_.reference is not None and (
        field["kind"] != "quantity" or filter_.reference != reference
    ):
        raise ValueError("Filter reference differs from the selected reference")


def _ordinary_filter(filter_: EventFilter, field: dict) -> tuple[str, list]:
    column, op, value = _column(field), filter_.op, filter_.value
    if op in {"empty", "filled"}:
        return f"{column} IS {'NOT ' if op == 'filled' else ''}NULL", []
    if field["kind"] == "text" and isinstance(value, str) and value.strip():
        if op == "contains":
            return f"contains(lower({column}), lower(?))", [value.strip()]
        if op == "eq":
            return f"lower({column}) = lower(?)", [value.strip()]
    if op == "eq" and (
        (field["kind"] == "flag" and type(value) is bool)
        or (field["kind"] == "choice" and value in {option["key"] for option in field["options"]})
    ):
        return f"{column} = ?", [value]
    raise ValueError(f"Invalid filter for field {field['key']}")


def _reliability(row: dict, flags: list[str]) -> dict[str, str]:
    date_status = "dated" if row["activity_date"] and row["date_basis"] == "explicit" else "undated"
    return {
        "value": "conflict" if "conflict" in flags else "unflagged",
        "date": "uncertain" if any(flag in DATE_FLAGS for flag in flags) else date_status,
        "duplication": "possible_duplicate" if "possible_duplicate" in flags else "unflagged",
    }


def _review_scope(query: EventQuery, filters: list, values: list) -> tuple[str, list]:
    # Explicit restrictions apply even to accepted rows and to the review queue.
    allowed = []
    for name, flags in FLAG_GROUPS.items():
        mode = getattr(query, name)
        if mode in ("exclude", "only", "dated"):
            match = "list_has_any(o.flags_json::VARCHAR[], ?::VARCHAR[])"
            filters.append(match if mode == "only" else f"NOT {match}")
            values.append(list(flags))
        if mode in ("include", "only"):
            allowed.extend(flags)
    if query.date_flags == "dated":
        filters.append("o.activity_date IS NOT NULL AND o.date_basis = 'explicit'")
    if query.review != "default" or not allowed:
        return REVIEW_SCOPES[query.review], []
    # Every warning must be allowed. Keep unknown future flags out by default.
    return (
        "(decision = 'accepted' OR (decision = 'unreviewed' AND list_has_all(?::VARCHAR[], flags_json::VARCHAR[])))",
        [allowed],
    )


def _row(payload: dict) -> dict:
    row = {
        **{key: payload[key] for key in ROW_COLUMNS},
        **{key: json.loads(payload[column]) for column, key in JSON_COLUMNS.items()},
    }
    row["reliability"] = _reliability(row, row["flags"])
    return row


def _csv_value(value):
    if isinstance(value, str) and re.match(r"^[\s\ufeff]*[=+\-@]", value):
        return "'" + value
    return value


@dataclass
class _Selection:
    cte: str
    params: list
    order: str
    topic: dict
    fields: dict[str, dict]
    references: dict[str, str]
    has_threshold: bool


class EventReader:
    def __init__(self, release: EventRelease):
        self.release = release

    @contextmanager
    def _connection(self):
        overlay = pa.table({
            key: pa.array([row[key] for row in self.release.reviews], pa.string()) for key in ("review_key", "decision")
        })
        with duckdb.connect(config={"threads": 2}) as connection:
            connection.register("event_reviews", overlay)
            yield connection

    def filtered_observations(self, query: EventQuery) -> _Selection:
        topic = self.release.topics.get(query.topic)
        if topic is None:
            raise ValueError("Topic not found in this release")
        build_path = self.release.path(topic)
        source_path = self.release.source_path
        fields = {field["key"]: field for field in topic["package"]["topic"]["fields"] if not field.get("retired")}
        references = {key: field.get("reference") or "unspecified" for key, field in fields.items()}
        for key, selected in query.references.items():
            field = fields.get(key)
            if (
                field is None or field["kind"] != "quantity"
                or selected not in QUANTITY_REFERENCES.get(field["family"], ())
                or references[key] not in {"unspecified", selected}
            ):
                raise ValueError(f"Invalid quantity reference for field {key}")
            references[key] = selected

        filters, values = [], []
        thresholds, thresholds_values = [], []
        if query.apis:
            filters.append("o.api IN (SELECT unnest(?))")
            values.append(query.apis)
        for column in ("operator", "rig"):
            if term := getattr(query, column).strip():
                filters.append(f"contains(lower(r.{column}), lower(?))")
                values.append(term)

        date_from, date_to = "o.activity_date", "o.activity_date"
        if (query.date_from or query.date_to) and query.date_basis == "report":
            filters.append("r.report_start <= r.report_end")
            date_from, date_to = "r.report_end", "r.report_start"
        if query.date_from:
            filters.append(f"{date_from} >= ?")
            values.append(query.date_from)
        if query.date_to:
            filters.append(f"{date_to} <= ?")
            values.append(query.date_to)

        numeric_bounds = {}
        for filter_ in query.filters:
            field = fields.get(filter_.field)
            if field is None or not field.get("filterable", True):
                raise ValueError(f"Unknown or unavailable filter field {filter_.field}")
            reference = references[filter_.field]
            _filter_context(filter_, field, reference)
            if field["kind"] in NUMERIC and filter_.op not in {"empty", "filled"}:
                sql, params = _threshold(filter_, field, reference)
                low, high = numeric_bounds.get(filter_.field, (-math.inf, math.inf))
                if filter_.op in {"eq", "gte"}:
                    low = max(low, filter_.value)
                if filter_.op in {"eq", "lte"}:
                    high = min(high, filter_.value)
                if low > high:
                    raise ValueError(f"Conflicting numeric filters for field {filter_.field}")
                numeric_bounds[filter_.field] = low, high
                thresholds.append(f"({sql})")
                thresholds_values.extend(params)
            else:
                sql, params = _ordinary_filter(filter_, field)
                filters.append(sql)
                values.extend(params)

        sort_params = []
        if query.sort in SORT_KEYS:
            sort = _quote(query.sort)
        elif query.sort in fields:
            field = fields[query.sort]
            sort = _column(field)
            if field["kind"] == "quantity":
                context, sort_params = _quantity_context(field, references[query.sort])
                sort = f"CASE WHEN {context} THEN {sort} END"
        else:
            raise ValueError("Unknown or unavailable sort field")
        order = f"ORDER BY sort_value {'DESC' if query.descending else 'ASC'} NULLS LAST, occurrence_id"
        review_scope, review_params = _review_scope(query, filters, values)
        where = " AND ".join(filters) or "TRUE"
        threshold = " AND ".join(thresholds) or "NULL::BOOLEAN"
        thresholds_scope = "TRUE"
        if thresholds:
            thresholds_scope = f"threshold_match IS {THRESHOLD_SCOPES[query.threshold or 'meets']}"
        elif query.threshold:
            raise ValueError("Add a numeric filter to inspect threshold results")

        # Both facets use the same predicates, ignoring only their own selection.
        cte = f"""
            WITH scoped AS (
                SELECT o.*, r.report_start, r.report_end, r.operator, r.rig,
                       coalesce(ev.decision, 'unreviewed') AS decision
                FROM read_parquet(?) o
                LEFT JOIN read_parquet(?) r USING (api, report_id, report_digest)
                LEFT JOIN event_reviews ev USING (review_key)
                WHERE {where}
            ), evaluated AS (
                SELECT *, ({threshold}) AS threshold_match, ({PENDING_SQL}) AS pending_review,
                          ({sort}) AS sort_value
                FROM scoped
            ), facets AS (
                SELECT *, ({review_scope}) AS in_review, ({thresholds_scope}) AS in_threshold
                FROM evaluated
            ), matching AS (
                SELECT * FROM facets WHERE in_review AND in_threshold
            )
        """
        return _Selection(
            cte, [build_path, source_path, *values, *thresholds_values, *sort_params, *review_params], order, topic, fields, references,
            bool(thresholds),
        )

    @staticmethod
    def _counts(connection, selection: _Selection) -> dict:
        return _rows(connection.execute(selection.cte + f"""
            SELECT count(*) FILTER (WHERE in_review AND in_threshold) AS observations,
                   count(DISTINCT (api, report_id)) FILTER (WHERE in_review AND in_threshold) AS reports,
                   count(DISTINCT api) FILTER (WHERE in_review AND in_threshold) AS wells,
                   count(*) FILTER (WHERE in_threshold AND pending_review) AS needs_review,
                   count(*) FILTER (WHERE in_threshold AND decision = 'rejected') AS rejected,
                   count(*) FILTER (WHERE in_review AND threshold_match IS TRUE) AS meets,
                   count(*) FILTER (WHERE in_review AND threshold_match IS FALSE) AS fails,
                   count(*) FILTER (
                       WHERE in_review AND threshold_match IS NULL AND {str(selection.has_threshold).upper()}
                   ) AS indeterminate
            FROM facets
        """, selection.params))[0]

    def query_events(self, query: EventQuery) -> dict:
        selection = self.filtered_observations(query)
        with self._connection() as connection:
            counts = self._counts(connection, selection)
            rows = _rows(connection.execute(
                selection.cte + f"SELECT {PAYLOAD_SQL} FROM matching {selection.order} LIMIT ? OFFSET ?",
                [*selection.params, query.page_size, (query.page - 1) * query.page_size],
            ))
        return {
            "total_count": counts["observations"], "rows": [_row(row) for row in rows], "counts": counts,
        }

    def statistics(self, query: EventQuery, field: str) -> dict:
        selection = self.filtered_observations(query)
        active = selection.fields.get(field)
        if field and active is None:
            raise ValueError("Unknown or unavailable statistics field")
        column = _column(active) if active else "status"
        with self._connection() as connection:
            counts = self._counts(connection, selection)
            connection.execute(
                "CREATE TEMP TABLE statistic_values AS " + selection.cte
                + f"SELECT api, {column} AS selected_value"
                + (f", {_column(active, '__qualifier')}, {_column(active, '__unit')}, {_column(active, '__reference')}"
                   if active and active["kind"] == "quantity" else "")
                + " FROM matching",
                selection.params,
            )
            apis = [row[0] for row in connection.execute("SELECT DISTINCT api FROM statistic_values ORDER BY api").fetchall()]
            if active and active["kind"] in NUMERIC:
                summary, buckets = self._numeric_statistics(connection, active, selection.references[field])
            else:
                summaries = connection.execute("""
                    SELECT selected_value, count(*) FROM statistic_values
                    GROUP BY selected_value ORDER BY count(*) DESC, selected_value
                """).fetchall()
                missing = next((count for value, count in summaries if value is None), 0)
                summary = {
                    "included": counts["observations"] - missing, "missing": missing, "qualified": 0,
                    "minimum": None, "maximum": None, "median": None, "mean": None,
                }
                buckets = [
                    {"label": str(value).lower() if type(value) is bool else str(value), "count": count}
                    for value, count in summaries if value is not None
                ]
        return {"counts": counts, "apis": apis, **summary, "buckets": buckets}

    @staticmethod
    def _numeric_statistics(connection, field: dict, reference: str) -> tuple[dict, list[dict]]:
        exact, params = "isfinite(selected_value)", []
        if field["kind"] == "quantity":
            context, params = _quantity_context(field, reference)
            exact += f" AND {_column(field, '__qualifier')} = 'equal' AND {context}"
        connection.execute(
            f"CREATE TEMP TABLE numeric_stats AS SELECT selected_value, coalesce({exact}, false) AS exact "
            "FROM statistic_values",
            params,
        )
        summary = _rows(connection.execute("""
            WITH scaled AS (
                SELECT *, greatest(max(abs(selected_value::DOUBLE)) FILTER (WHERE exact) OVER (), 1) AS scale
                FROM numeric_stats
            )
            SELECT count(*) FILTER (WHERE exact) AS included,
                   count(*) FILTER (WHERE selected_value IS NULL) AS missing,
                   count(*) FILTER (WHERE selected_value IS NOT NULL AND NOT exact) AS qualified,
                   min(selected_value) FILTER (WHERE exact) AS minimum,
                   max(selected_value) FILTER (WHERE exact) AS maximum,
                   median(selected_value) FILTER (WHERE exact) AS median,
                   avg(selected_value / scale) FILTER (WHERE exact) * max(scale) AS mean
            FROM scaled
        """))[0]
        if not summary["included"]:
            return summary, []
        low, high = summary["minimum"], summary["maximum"]
        if low == high:
            return summary, [{"label": f"{low:g}", "count": summary["included"]}]
        # Halving before subtraction keeps even opposite-sign extreme values finite.
        half_range = high / 2 - low / 2
        if half_range == 0:
            return summary, [{"label": f"{low:g} – {high:g}", "count": summary["included"]}]
        bins = dict(connection.execute("""
            SELECT least(9, greatest(0, floor(10 * ((selected_value / 2 - ?) / ?))))::INT AS bucket,
                   count(*) FROM numeric_stats WHERE exact GROUP BY bucket
        """, [low / 2, half_range]).fetchall())
        edges = [low * (1 - i / 10) + high * (i / 10) for i in range(11)]
        labels = [f"{edge:.6g}" for edge in edges]
        if len(set(labels)) < len(set(edges)):
            labels = [repr(edge) for edge in edges]
        return summary, [
            {"label": f"{labels[index]} – {labels[index + 1]}", "count": bins.get(index, 0)}
            for index in range(10)
        ]

    def export_csv(self, query: EventQuery) -> Generator[str, None, None]:
        selection = self.filtered_observations(query)
        return self._stream_csv(query, selection)

    def _stream_csv(self, query: EventQuery, selection: _Selection) -> Generator[str, None, None]:
        metadata = ("release_id", "topic", "topic_version", "review_revision")
        columns = (*ROW_COLUMNS, "report_digest", "rules_json", "flags_json")
        detail_columns = [
            (key, suffix)
            for key, field in selection.fields.items()
            for suffix in (
                ("value", "high", "qualifier", "unit", "reference", "raw", "raw_unit", "start", "end")
                if field["kind"] == "quantity" else ("value", "raw", "start", "end")
            )
        ]
        header = [f"f_{key}" + ("" if name == "value" else f"__{name}") for key, name in detail_columns]
        with self._connection() as connection:
            cursor = connection.execute(
                selection.cte + f"SELECT {PAYLOAD_SQL}, report_digest FROM matching {selection.order}", selection.params,
            )
            buffer = io.StringIO(newline="")
            writer = csv.writer(buffer, quoting=csv.QUOTE_NONNUMERIC)
            buffer.write("\ufeff")
            writer.writerow([*metadata, *columns, "value_reliability", "date_reliability", "duplication_risk", *header])
            while batch := cursor.fetchmany(1000):
                for row in _rows(cursor, batch):
                    values = json.loads(row["fields_json"])
                    reliability = _reliability(row, json.loads(row["flags_json"]))
                    writer.writerow([
                        self.release.id, query.topic, selection.topic["version"], self.release.revision,
                        *(
                            row[key] if key == "report_id" and re.fullmatch(r"[+-]?[0-9]+", row[key])
                            else _csv_value(row[key]) for key in columns
                        ),
                        reliability["value"], reliability["date"], reliability["duplication"],
                        *(_csv_value(values.get(key, {}).get(name)) for key, name in detail_columns),
                    ])
                yield buffer.getvalue()
                buffer.seek(0)
                buffer.truncate(0)
            if buffer.tell():
                yield buffer.getvalue()

    def observation(self, occurrence_id: str) -> dict:
        build_topics = {self.release.path(topic): key for key, topic in self.release.topics.items()}
        build_paths = list(build_topics)
        if not build_paths:
            raise ValueError("Observation not found in this release")
        source_path = self.release.source_path
        with self._connection() as connection:
            rows = _rows(connection.execute(f"""
                SELECT {OBSERVATION_SQL}, r.report_start, r.report_end, r.operator, r.rig, r.text, o.filename,
                       coalesce(ev.decision, 'unreviewed') AS decision
                FROM read_parquet(?, union_by_name=true, filename=true) o
                LEFT JOIN read_parquet(?) r USING (api, report_id, report_digest)
                LEFT JOIN event_reviews ev USING (review_key)
                WHERE o.occurrence_id = ?
            """, [build_paths, source_path, occurrence_id]))
            if not rows:
                raise ValueError("Observation not found in this release")
            row = rows[0]
            row["topic_key"] = build_topics[row["filename"]]
        if row["text"] is None:
            raise ValueError("The saved report evidence is unavailable")
        reviews = [
            {key: item[key] for key in REVIEW_COLUMNS}
            for item in self.release.review_history(row["review_key"])
        ]
        return {**_row(row), "text": row["text"], "report_digest": row["report_digest"],
                "topic_key": row["topic_key"], "reviews": reviews}

    def unresolved(self) -> dict[str, int]:
        with self._connection() as connection:
            return {
                key: connection.execute(f"""
                    SELECT count(*) FROM (
                        SELECT flags_json, coalesce(er.decision, 'unreviewed') AS decision
                        FROM read_parquet(?) o LEFT JOIN event_reviews er USING (review_key)
                    ) WHERE {PENDING_SQL}
                """, [self.release.path(topic)]).fetchone()[0]
                for key, topic in self.release.topics.items()
            }


PAGE_SIZE = 25
_REPORT_JOIN = "JOIN read_parquet(?) r USING (api, report_id, report_digest)"
_DIAGNOSTIC_ORDER = 'api, report_id, "start", "end", rule, reason, excluded_by'


def _report_scope(query: EventQuery, diagnostics_path: str, source_path: str) -> tuple[str, list, list[str]]:
    conditions, params, ignored = [], [], []
    report_conditions, report_params = [], []
    if query.apis:
        conditions.append("d.api IN (SELECT unnest(?))")
        params.append(query.apis)
    for column in ("operator", "rig"):
        if term := getattr(query, column).strip():
            report_conditions.append(f"contains(lower(r.{column}), lower(?))")
            report_params.append(term)
    if query.date_from or query.date_to:
        if query.date_basis == "activity":
            ignored.append("activity_dates")
        else:
            report_conditions.append("r.report_start <= r.report_end")
            if query.date_from:
                report_conditions.append("r.report_end >= ?")
                report_params.append(query.date_from)
            if query.date_to:
                report_conditions.append("r.report_start <= ?")
                report_params.append(query.date_to)
    if query.filters or query.references:
        ignored.append("observation_fields")
    if query.threshold:
        ignored.append("threshold")
    if query.review not in {"default", "all"}:
        ignored.append("review")
    if (query.value_flags, query.date_flags, query.duplicate_flags) != ("auto", "auto", "auto"):
        ignored.append("reliability")

    join = _REPORT_JOIN if report_conditions else ""
    paths = [diagnostics_path, source_path] if report_conditions else [diagnostics_path]
    where = " AND ".join([*conditions, *report_conditions]) or "TRUE"
    return f"SELECT d.* FROM read_parquet(?) d {join} WHERE {where}", paths + params + report_params, ignored


def _with_evidence(row: dict) -> dict:
    text = row.pop("text")
    start, end = row["start"], row["end"]
    if text is not None and start is not None and end is not None and 0 <= start < end <= len(text):
        excerpt_start = max(0, start - 160)
        return dict(row, excerpt=text[excerpt_start:end + 160], excerpt_start=excerpt_start, raw=text[start:end])
    return dict(row, excerpt=None, excerpt_start=None, raw=None)


def diagnostic_query(release: EventRelease, query: EventQuery, kind: str) -> dict:
    page = query.page
    topic = release.topics[query.topic]
    source_path = release.source_path
    scope_sql, params, ignored = _report_scope(query, release.path(topic, "diagnostics.parquet"), source_path)
    kind_sql = {"all": "TRUE", "excluded": "excluded_by IS NOT NULL", "unresolved": "excluded_by IS NULL"}[kind]
    offset = (page - 1) * PAGE_SIZE

    with duckdb.connect(config={"threads": 2}) as connection:
        total, excluded = connection.execute(
            f"SELECT count(*), count(excluded_by) FROM ({scope_sql})", params,
        ).fetchone()
        counts = {"excluded": excluded, "unresolved": total - excluded}
        selected = total if kind == "all" else counts[kind]
        rows = _rows(connection.execute(f"""
            WITH page AS (
                SELECT * FROM ({scope_sql}) WHERE {kind_sql}
                ORDER BY {_DIAGNOSTIC_ORDER} LIMIT ? OFFSET ?
            )
            SELECT page.* EXCLUDE (report_digest), r.report_start, r.report_end, r.operator, r.rig, r.text,
                   CASE WHEN page.excluded_by IS NULL THEN 'unresolved' ELSE 'excluded' END AS kind
            FROM page LEFT {_REPORT_JOIN}
            ORDER BY {_DIAGNOSTIC_ORDER}
        """, [*params, PAGE_SIZE, offset, source_path])) if offset < selected else []
    return {
        "total_count": selected, "counts": counts, "ignored_filters": ignored,
        "rows": [_with_evidence(row) for row in rows],
    }
