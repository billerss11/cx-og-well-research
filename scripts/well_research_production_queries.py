"""Standalone well-production queries matching the current CX application."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

from well_research_core import duckdb_df, norm_api, parquet_path, parquet_sql, to_jsonable


PRODUCTION_UNITS = {
    "oil_bbl": "bbl",
    "gas_mcf": "Mcf",
    "water_bbl": "bbl",
    "oil_bpd": "bbl/day",
    "gas_mcfpd": "Mcf/day",
    "water_bpd": "bbl/day",
}

RATE_BASIS = {
    "whole_well_and_comparison": (
        "Monthly volume divided by calendar days in the production month."
    ),
    "production_stream": (
        "Monthly stream volume divided by reported Days On Prod only when all "
        "source rows agree and the value is valid for the calendar month."
    ),
}

_DIMENSION_FIELDS = {
    "completion": "completion_name",
    "product": "product_code",
    "interval": "production_interval_code",
}


def _api_value(value: Any) -> str:
    raw = str(value).strip()
    return norm_api(raw) or raw


def _api_sql(column: str) -> str:
    return (
        "COALESCE(NULLIF(REGEXP_REPLACE(CAST("
        + column
        + " AS VARCHAR), '[^0-9]', '', 'g'), ''), "
        "TRIM(CAST("
        + column
        + " AS VARCHAR)))"
    )


def _api_values(values: Iterable[str]) -> list[str]:
    result = list(
        dict.fromkeys(_api_value(value) for value in values if str(value).strip())
    )
    if not result:
        raise ValueError("Provide at least one API well number")
    return result


def _date_value(value: str | date | datetime | None, name: str) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"{name} must be an ISO date (YYYY-MM-DD)") from error
    if parsed.isoformat() != text:
        raise ValueError(f"{name} must be an ISO date (YYYY-MM-DD)")
    return text


def _date_window(
    date_from: str | date | datetime | None,
    date_to: str | date | datetime | None,
) -> tuple[str | None, str | None]:
    start = _date_value(date_from, "date_from")
    end = _date_value(date_to, "date_to")
    if start and end and start > end:
        raise ValueError("date_from must be on or before date_to")
    return start, end


def _require_sources(data_dir: Path) -> None:
    missing = [
        parquet_path(data_dir, key).name
        for key in ("production", "boreholes")
        if not parquet_path(data_dir, key).is_file()
    ]
    if missing:
        raise FileNotFoundError(
            "Missing required production datasets: " + ", ".join(missing)
        )


def _records(frame) -> list[dict[str, Any]]:
    if "production_date" in frame:
        frame = frame.copy()
        frame["production_date"] = frame["production_date"].dt.date
    return to_jsonable(frame.to_dict(orient="records"))


def _stream_rows(data_dir: Path, api_well_numbers: list[str]) -> list[dict[str, Any]]:
    _require_sources(data_dir)
    placeholders = ", ".join("?" for _ in api_well_numbers)
    production_api = _api_sql('"Api Well Number"')
    borehole_api = _api_sql("API_WELL_NUMBER")
    frame = duckdb_df(
        f"""
        WITH metadata AS (
            SELECT
                {borehole_api} AS api_well_number,
                NULLIF(
                    TRIM(CONCAT_WS(' ', WELL_NAME, WELL_NAME_SUFFIX)),
                    ''
                ) AS well_name,
                COMPANY_NAME AS operator_name
            FROM {parquet_sql(data_dir, "boreholes")}
            WHERE {borehole_api} IN ({placeholders})
        ),
        grouped AS (
            SELECT
                {production_api} AS api_well_number,
                CAST("Production Date" AS DATE) AS production_date,
                NULLIF(TRIM("Completion Name"), '') AS completion_name,
                NULLIF(TRIM("Production Interval Code"), '')
                    AS production_interval_code,
                NULLIF(TRIM("Product Code"), '') AS product_code,
                SUM(COALESCE("Monthly Oil Volume", 0)) AS oil_bbl,
                SUM(COALESCE("Monthly Gas Volume", 0)) AS gas_mcf,
                SUM(COALESCE("Monthly Water Volume", 0)) AS water_bbl,
                MIN("Days On Prod") AS minimum_days_on_production,
                MAX("Days On Prod") AS maximum_days_on_production,
                COUNT(*) FILTER (WHERE "Days On Prod" IS NULL)
                    AS missing_days_count,
                DAY(LAST_DAY("Production Date")) AS calendar_days
            FROM {parquet_sql(data_dir, "production")}
            WHERE {production_api} IN ({placeholders})
            GROUP BY
                {production_api},
                "Production Date",
                NULLIF(TRIM("Completion Name"), ''),
                NULLIF(TRIM("Production Interval Code"), ''),
                NULLIF(TRIM("Product Code"), '')
        ),
        validated AS (
            SELECT
                *,
                CASE
                    WHEN minimum_days_on_production IS NOT DISTINCT FROM
                        maximum_days_on_production
                    THEN maximum_days_on_production
                    ELSE NULL
                END AS days_on_production,
                CASE
                    WHEN missing_days_count > 0
                        OR minimum_days_on_production IS NULL
                        OR maximum_days_on_production IS NULL
                    THEN NULL
                    WHEN minimum_days_on_production IS DISTINCT FROM
                        maximum_days_on_production
                    THEN NULL
                    WHEN maximum_days_on_production <= 0
                        OR maximum_days_on_production > calendar_days
                    THEN NULL
                    ELSE maximum_days_on_production
                END AS rate_denominator_days,
                CASE
                    WHEN missing_days_count > 0
                        OR minimum_days_on_production IS NULL
                        OR maximum_days_on_production IS NULL
                    THEN 'missing_reported_days'
                    WHEN minimum_days_on_production IS DISTINCT FROM
                        maximum_days_on_production
                    THEN 'conflicting_reported_days'
                    WHEN maximum_days_on_production <= 0
                    THEN 'nonpositive_reported_days'
                    WHEN maximum_days_on_production > calendar_days
                    THEN 'reported_days_exceed_month'
                    ELSE 'valid'
                END AS rate_status
            FROM grouped
        )
        SELECT
            api_well_number,
            production_date,
            completion_name,
            production_interval_code,
            product_code,
            oil_bbl,
            gas_mcf,
            water_bbl,
            days_on_production,
            maximum_days_on_production AS _maximum_days_on_production,
            calendar_days,
            oil_bbl / rate_denominator_days AS oil_bpd,
            gas_mcf / rate_denominator_days AS gas_mcfpd,
            water_bbl / rate_denominator_days AS water_bpd,
            'reported_production_days' AS rate_basis,
            rate_status,
            metadata.well_name,
            metadata.operator_name
        FROM validated
        LEFT JOIN metadata USING (api_well_number)
        ORDER BY
            api_well_number,
            completion_name NULLS LAST,
            production_interval_code NULLS LAST,
            product_code NULLS LAST,
            production_date
        """,
        [*api_well_numbers, *api_well_numbers],
    )
    return _records(frame)


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "oil_bbl": sum(row.get("oil_bbl") or 0 for row in rows),
        "gas_mcf": sum(row.get("gas_mcf") or 0 for row in rows),
        "water_bbl": sum(row.get("water_bbl") or 0 for row in rows),
        "months": len(rows),
    }


def _has_volume(row: dict[str, Any]) -> bool:
    return bool(
        row.get("oil_bbl") or row.get("gas_mcf") or row.get("water_bbl")
    )


def _visible_rows(
    rows: list[dict[str, Any]],
    date_from: str | None,
    date_to: str | None,
    trim_inactive: bool,
) -> list[dict[str, Any]]:
    selected = [
        row
        for row in rows
        if (not date_from or str(row["production_date"]) >= date_from)
        and (not date_to or str(row["production_date"]) <= date_to)
    ]
    if not trim_inactive or not selected:
        return selected
    first = next(
        (index for index, row in enumerate(selected) if _has_volume(row)),
        -1,
    )
    if first < 0:
        return []
    last = next(
        index
        for index in range(len(selected) - 1, -1, -1)
        if _has_volume(selected[index])
    )
    return selected[first : last + 1]


def _calendar_monthly(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    monthly: dict[str, dict[str, Any]] = {}
    for source in rows:
        production_date = source["production_date"]
        target = monthly.setdefault(
            production_date,
            {
                "production_date": production_date,
                "oil_bbl": 0,
                "gas_mcf": 0,
                "water_bbl": 0,
                "days_on_production": None,
                "calendar_days": source["calendar_days"],
            },
        )
        for field in ("oil_bbl", "gas_mcf", "water_bbl"):
            target[field] += source.get(field) or 0
        days = source.get("days_on_production")
        if days is not None:
            target["days_on_production"] = max(
                target["days_on_production"] or 0,
                days,
            )
    result = []
    for production_date in sorted(monthly):
        row = monthly[production_date]
        calendar_days = row["calendar_days"]
        row.update(
            {
                "oil_bpd": row["oil_bbl"] / calendar_days,
                "gas_mcfpd": row["gas_mcf"] / calendar_days,
                "water_bpd": row["water_bbl"] / calendar_days,
                "rate_basis": "calendar_days",
                "rate_status": "valid",
            }
        )
        result.append(row)
    return result


def _build_productions(
    data_dir: Path,
    api_well_numbers: list[str],
) -> dict[str, dict[str, Any]]:
    stream_rows = _stream_rows(data_dir, api_well_numbers)
    whole_by_api_date: dict[tuple[str, str], dict[str, Any]] = {}
    streams_by_key: dict[
        tuple[str, str | None, str | None, str | None],
        dict[str, Any],
    ] = {}
    metadata_by_api: dict[str, dict[str, Any]] = {}

    for source in stream_rows:
        row = dict(source)
        api_well_number = str(row.pop("api_well_number"))
        metadata_by_api.setdefault(
            api_well_number,
            {
                "well_name": row.pop("well_name"),
                "operator_name": row.pop("operator_name"),
            },
        )
        maximum_days = row.pop("_maximum_days_on_production")
        production_date = row["production_date"]
        whole_row = whole_by_api_date.setdefault(
            (api_well_number, production_date),
            {
                "production_date": production_date,
                "oil_bbl": 0,
                "gas_mcf": 0,
                "water_bbl": 0,
                "days_on_production": None,
                "calendar_days": row["calendar_days"],
            },
        )
        for field in ("oil_bbl", "gas_mcf", "water_bbl"):
            whole_row[field] += row.get(field) or 0
        if maximum_days is not None:
            whole_row["days_on_production"] = max(
                whole_row["days_on_production"] or 0,
                maximum_days,
            )

        key = (
            api_well_number,
            row.pop("completion_name"),
            row.pop("production_interval_code"),
            row.pop("product_code"),
        )
        stream = streams_by_key.setdefault(
            key,
            {
                "completion_name": key[1],
                "production_interval_code": key[2],
                "product_code": key[3],
                "rows": [],
            },
        )
        stream["rows"].append(row)

    productions: dict[str, dict[str, Any]] = {}
    for api_well_number in api_well_numbers:
        dates = sorted(
            production_date
            for row_api, production_date in whole_by_api_date
            if row_api == api_well_number
        )
        whole_rows = []
        for production_date in dates:
            row = whole_by_api_date[(api_well_number, production_date)]
            calendar_days = row["calendar_days"]
            row.update(
                {
                    "oil_bpd": row["oil_bbl"] / calendar_days,
                    "gas_mcfpd": row["gas_mcf"] / calendar_days,
                    "water_bpd": row["water_bbl"] / calendar_days,
                    "rate_basis": "calendar_days",
                    "rate_status": "valid",
                }
            )
            whole_rows.append(row)
        streams = [
            stream
            for key, stream in streams_by_key.items()
            if key[0] == api_well_number
        ]
        for stream in streams:
            stream["summary"] = _summary(stream["rows"])
        productions[api_well_number] = {
            **metadata_by_api.get(
                api_well_number,
                {"well_name": None, "operator_name": None},
            ),
            "summary": _summary(whole_rows),
            "rows": whole_rows,
            "streams": streams,
        }
    return productions


def _filter_matches(actual: Any, requested: str | None) -> bool:
    if requested is None:
        return True
    normalized = requested.strip()
    if not normalized:
        return actual is None
    return (
        actual is not None
        and str(actual).strip().casefold() == normalized.casefold()
    )


def _sample_rows(
    rows: list[dict[str, Any]],
    sample_limit: int | None,
) -> tuple[list[dict[str, Any]], bool]:
    if sample_limit is None:
        return rows, False
    if isinstance(sample_limit, bool) or sample_limit <= 0:
        raise ValueError("sample_limit must be a positive integer")
    return rows[:sample_limit], len(rows) > sample_limit


def well_production(
    data_dir: Path,
    api: str,
    *,
    date_from: str | date | datetime | None = None,
    date_to: str | date | datetime | None = None,
    completion: str | None = None,
    interval: str | None = None,
    product: str | None = None,
    trim_inactive: bool = False,
) -> dict[str, Any]:
    """Return a whole-well series and joint completion/interval/product streams."""
    api_well_number = _api_values([api])[0]
    start, end = _date_window(date_from, date_to)
    production = _build_productions(data_dir, [api_well_number])[api_well_number]

    full_rows = production["rows"]
    rows = _visible_rows(full_rows, start, end, trim_inactive)
    streams = []
    for original in production["streams"]:
        if not (
            _filter_matches(original["completion_name"], completion)
            and _filter_matches(original["production_interval_code"], interval)
            and _filter_matches(original["product_code"], product)
        ):
            continue
        stream = {key: value for key, value in original.items() if key != "rows"}
        full_stream_rows = original["rows"]
        visible = _visible_rows(full_stream_rows, start, end, trim_inactive)
        stream.update(
            {
                "full_range_summary": original["summary"],
                "summary": _summary(visible),
                "row_count": len(visible),
                "full_range_row_count": len(full_stream_rows),
                "rows": visible,
            }
        )
        streams.append(stream)

    result = {
        "api_well_number": api_well_number,
        "well_name": production["well_name"],
        "operator_name": production["operator_name"],
        "date_from": start,
        "date_to": end,
        "trim_inactive": bool(trim_inactive),
        "stream_filters": {
            "completion_name": completion,
            "production_interval_code": interval,
            "product_code": product,
        },
        "rate_basis": RATE_BASIS,
        "units": PRODUCTION_UNITS,
        "full_range_summary": production["summary"],
        "summary": _summary(rows),
        "row_count": len(rows),
        "full_range_row_count": len(full_rows),
        "rows": rows,
        "stream_count": len(streams),
        "streams": streams,
        "summary_scope": "whole_well",
    }
    invalid_rates = sum(
        row["rate_status"] != "valid"
        for stream in streams for row in stream["rows"]
    )
    result["invalid_stream_rate_row_count"] = invalid_rates
    result["warnings"] = []
    if invalid_rates:
        result["warnings"].append(
            f"{invalid_rates} stream-month rows have unavailable reported-day rates; their volumes are retained."
        )
    if any(value is not None for value in (completion, interval, product)):
        result["warnings"].append(
            "Stream filters apply to streams only; top-level rows and summary describe the whole well."
        )
    return result


def production_comparison(
    data_dir: Path,
    apis: list[str],
    group_by: str,
    sample_limit: int | None = None,
    *,
    date_from: str | date | datetime | None = None,
    date_to: str | date | datetime | None = None,
    trim_inactive: bool = False,
) -> dict[str, Any]:
    """Compare full monthly production series, optionally applying display filters."""
    api_well_numbers = _api_values(apis)
    normalized_group = group_by.strip().lower()
    if normalized_group not in ("well", *_DIMENSION_FIELDS):
        raise ValueError("group_by must be one of: well, completion, product, interval")
    start, end = _date_window(date_from, date_to)
    if sample_limit is not None:
        _sample_rows([], sample_limit)

    productions = _build_productions(data_dir, api_well_numbers)
    series: list[dict[str, Any]] = []
    full_range_totals = {
        "well_count": len(api_well_numbers),
        "series_count": 0,
        "oil_bbl": 0,
        "gas_mcf": 0,
        "water_bbl": 0,
    }

    for api_well_number in api_well_numbers:
        production = productions[api_well_number]
        well_name = production["well_name"]
        operator_name = production["operator_name"]
        well_label = (
            f"{well_name} · {api_well_number}" if well_name else api_well_number
        )
        for field in ("oil_bbl", "gas_mcf", "water_bbl"):
            full_range_totals[field] += production["summary"][field]

        groups: list[tuple[str | None, list[dict[str, Any]]]]
        if normalized_group == "well":
            groups = [(None, production["rows"])]
        else:
            dimension_field = _DIMENSION_FIELDS[normalized_group]
            grouped_streams: dict[str | None, list[dict[str, Any]]] = {}
            for stream in production["streams"]:
                grouped_streams.setdefault(stream[dimension_field], []).append(stream)
            groups = [
                (
                    dimension_value,
                    _calendar_monthly(
                        [
                            row
                            for stream in grouped
                            for row in stream["rows"]
                        ]
                    ),
                )
                for dimension_value, grouped in grouped_streams.items()
            ]

        for dimension_value, full_rows in groups:
            visible = _visible_rows(full_rows, start, end, trim_inactive)
            returned_rows, truncated = _sample_rows(visible, sample_limit)
            label_value = dimension_value or "Not reported"
            item = {
                "series_key": (
                    api_well_number
                    if normalized_group == "well"
                    else f"{api_well_number}:{normalized_group}:{label_value}"
                ),
                "label": (
                    well_label
                    if normalized_group == "well"
                    else f"{well_label} · {normalized_group.title()} {label_value}"
                ),
                "api_well_number": api_well_number,
                "well_name": well_name,
                "operator_name": operator_name,
                "completion_name": (
                    dimension_value if normalized_group == "completion" else None
                ),
                "production_interval_code": (
                    dimension_value if normalized_group == "interval" else None
                ),
                "product_code": (
                    dimension_value if normalized_group == "product" else None
                ),
                "full_range_summary": _summary(full_rows),
                "summary": _summary(visible),
                "full_range_row_count": len(full_rows),
                "row_count": len(visible),
                "rows": returned_rows,
                "truncated": truncated,
            }
            if sample_limit is not None:
                item["sample_limit"] = sample_limit
            series.append(item)

    full_range_totals["series_count"] = len(series)
    totals = {
        "well_count": len(api_well_numbers),
        "series_count": len(series),
        "oil_bbl": sum(item["summary"]["oil_bbl"] for item in series),
        "gas_mcf": sum(item["summary"]["gas_mcf"] for item in series),
        "water_bbl": sum(item["summary"]["water_bbl"] for item in series),
    }
    result = {
        "group_by": normalized_group,
        "api_well_numbers": api_well_numbers,
        "date_from": start,
        "date_to": end,
        "trim_inactive": bool(trim_inactive),
        "rate_basis": RATE_BASIS["whole_well_and_comparison"],
        "units": PRODUCTION_UNITS,
        "full_range_totals": full_range_totals,
        "totals": totals,
        "series": series,
    }
    if sample_limit is not None:
        result["sample_limit"] = sample_limit
    return result
