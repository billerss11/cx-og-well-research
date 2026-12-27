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

_VOLUME_RATES = {"oil_bbl": "oil_bpd", "gas_mcf": "gas_mcfpd", "water_bbl": "water_bpd"}

MONTHLY_VOLUME_SUMS = """
    CASE WHEN COUNT(TRY_CAST("Monthly Oil Volume" AS DOUBLE)) = COUNT(*)
        THEN SUM(TRY_CAST("Monthly Oil Volume" AS DOUBLE)) END AS oil_bbl,
    CASE WHEN COUNT(TRY_CAST("Monthly Gas Volume" AS DOUBLE)) = COUNT(*)
        THEN SUM(TRY_CAST("Monthly Gas Volume" AS DOUBLE)) END AS gas_mcf,
    CASE WHEN COUNT(TRY_CAST("Monthly Water Volume" AS DOUBLE)) = COUNT(*)
        THEN SUM(TRY_CAST("Monthly Water Volume" AS DOUBLE)) END AS water_bbl
"""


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
                {MONTHLY_VOLUME_SUMS},
                MIN("Days On Prod") AS minimum_days_on_production,
                MAX("Days On Prod") AS maximum_days_on_production,
                COUNT(*) FILTER (WHERE "Days On Prod" IS NULL)
                    AS missing_days_count,
                DAY(LAST_DAY("Production Date")) AS calendar_days
            FROM {parquet_sql(data_dir, "production")}
            WHERE {production_api} IN ({placeholders})
                AND "Production Date" IS NOT NULL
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


def _volume_totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Total complete observations per product, preserving an entirely unknown series."""
    totals = dict.fromkeys(_VOLUME_RATES, None if rows else 0)
    for row in rows:
        for field in _VOLUME_RATES:
            if row[field] is not None:
                totals[field] = (totals[field] or 0) + row[field]
    return totals


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {**_volume_totals(rows), "months": len(rows)}


def _volume_warnings(api: str, selected: list[dict], history: list[dict]) -> list[str]:
    warnings = []
    for field in _VOLUME_RATES:
        missing = sum(row[field] is None for row in history)
        if missing:
            in_period = sum(row[field] is None for row in selected)
            warnings.append(
                f"{api} {field} totals exclude incomplete months "
                f"({in_period} of {len(selected)} in the selected period, "
                f"{missing} of {len(history)} in the full history)."
            )
    return warnings


def _reported_inactive(row: dict[str, Any]) -> bool:
    return all(row[field] == 0 for field in _VOLUME_RATES)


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
        (index for index, row in enumerate(selected) if not _reported_inactive(row)),
        -1,
    )
    if first < 0:
        return []
    last = next(
        index
        for index in range(len(selected) - 1, -1, -1)
        if not _reported_inactive(selected[index])
    )
    return selected[first : last + 1]


def _add_stream(monthly: dict, row: dict, days: int | None) -> None:
    production_date = row["production_date"]
    month = monthly.setdefault(production_date, {
        "production_date": production_date,
        "calendar_days": row["calendar_days"],
        "days_on_production": None,
        **dict.fromkeys(_VOLUME_RATES, 0),
    })
    for field in _VOLUME_RATES:
        if row[field] is None:
            month[field] = None
        elif month[field] is not None:
            month[field] += row[field]
    previous_days = month["days_on_production"]
    if days is not None and (previous_days is None or days > previous_days):
        month["days_on_production"] = days


def _calendar_rows(monthly: dict) -> list[dict[str, Any]]:
    result = []
    for production_date in sorted(monthly):
        row = monthly[production_date]
        for field, rate in _VOLUME_RATES.items():
            row[rate] = None if row[field] is None else row[field] / row["calendar_days"]
        row.update(rate_basis="calendar_days", rate_status="valid")
        result.append(row)
    return result


def _build_productions(
    data_dir: Path,
    api_well_numbers: list[str],
) -> dict[str, dict[str, Any]]:
    stream_rows = _stream_rows(data_dir, api_well_numbers)
    months_by_api = {api: {} for api in api_well_numbers}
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
        _add_stream(months_by_api[api_well_number], row, maximum_days)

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
        whole_rows = _calendar_rows(months_by_api[api_well_number])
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
    result["warnings"] = _volume_warnings(api_well_number, rows, full_rows)
    if invalid_rates:
        result["warnings"].append(
            f"{invalid_rates} stream-month rows have unavailable reported-day rates; their volumes are retained."
        )
    if any(value is not None for value in (completion, interval, product)):
        result["warnings"].append(
            "Stream filters apply to streams only; top-level rows and summary describe the whole well."
        )
    return result


def add_metric_volumes(data: dict) -> None:
    """Add metric values beside the original measurements without changing rate denominators."""
    fields = {
        "oil_bbl": ("oil_m3", 0.158987294928), "gas_mcf": ("gas_m3", 28.316846592),
        "water_bbl": ("water_m3", 0.158987294928),
        "oil_bpd": ("oil_m3_per_day", 0.158987294928), "gas_mcfpd": ("gas_m3_per_day", 28.316846592),
        "water_bpd": ("water_m3_per_day", 0.158987294928),
    }

    def convert(row):
        for field, (key, factor) in fields.items():
            if field in row:
                row[key] = None if row[field] is None else row[field] * factor

    data["units"] = {**data["units"], **{name: "m³/day" if name.endswith("_per_day") else "m³"
                                       for name, _ in fields.values()}}
    for item in (data, *data.get("streams", []), *data.get("series", []), data.get("display", {})):
        for key in ("totals", "full_range_totals", "summary", "full_range_summary", "display_summary"):
            if key in item:
                convert(item[key])
        for row in item.get("rows", []):
            convert(row)


def _display_summary(visible, trim):
    # The desktop trims to the first and last nonzero volume. Keep incomplete
    # endpoint observations in the source series and report this scope separately.
    if trim:
        first = next((i for i, row in enumerate(visible) if any(row[k] for k in _VOLUME_RATES)), None)
        if first is None:
            return _summary([])
        last = next(i for i in range(len(visible) - 1, first - 1, -1)
                    if any(visible[i][k] for k in _VOLUME_RATES))
        visible = visible[first:last+1]
    return _summary(visible)


def production_comparison(
    data_dir: Path,
    apis: list[str],
    group_by: str,
    sample_limit: int | None = None,
    *,
    date_from: str | date | datetime | None = None,
    date_to: str | date | datetime | None = None,
    trim_inactive: bool = False,
    series_keys: list[str] | None = None,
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
    full_summaries = []
    selected_summaries = []
    warnings = []

    for api_well_number in api_well_numbers:
        production = productions[api_well_number]
        well_name = production["well_name"]
        operator_name = production["operator_name"]
        well_label = (
            f"{well_name} · {api_well_number}" if well_name else api_well_number
        )
        if production["rows"]:
            full_summaries.append(production["summary"])
        selected = _visible_rows(production["rows"], start, end, trim_inactive)
        warnings.extend(_volume_warnings(api_well_number, selected, production["rows"]))
        if selected:
            selected_summaries.append(_summary(selected))

        groups: list[tuple[str | None, list[dict[str, Any]]]]
        if normalized_group == "well":
            groups = [(None, production["rows"])]
        else:
            dimension_field = _DIMENSION_FIELDS[normalized_group]
            months_by_dimension = {}
            for stream in production["streams"]:
                monthly = months_by_dimension.setdefault(stream[dimension_field], {})
                for row in stream["rows"]:
                    _add_stream(monthly, row, row["days_on_production"])
            groups = [
                (value, _calendar_rows(monthly))
                for value, monthly in months_by_dimension.items()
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
                "display_summary": _display_summary(visible, trim_inactive),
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

    selected_keys = set(series_keys) if series_keys is not None else {item["series_key"] for item in series}
    unknown = selected_keys.difference(item["series_key"] for item in series)
    if unknown:
        raise ValueError("Unknown comparison series: " + ", ".join(sorted(unknown)))
    displayed = []
    for item in series:
        item["selected"] = item["series_key"] in selected_keys
        if item["selected"] and item["display_summary"]["months"]:
            displayed.append(item["display_summary"])
    counts = {"well_count": len(api_well_numbers), "series_count": len(series)}
    result = {
        "group_by": normalized_group,
        "api_well_numbers": api_well_numbers,
        "date_from": start,
        "date_to": end,
        "trim_inactive": bool(trim_inactive),
        "rate_basis": RATE_BASIS["whole_well_and_comparison"],
        "units": PRODUCTION_UNITS,
        "full_range_totals": {**counts, **_volume_totals(full_summaries)},
        "totals": {**counts, **_volume_totals(selected_summaries)},
        "display": {"selected_series": len(selected_keys), "nonempty_series": len(displayed),
                    "empty_series": len(selected_keys) - len(displayed), "totals": _volume_totals(displayed)},
        "warnings": warnings,
        "series": series,
    }
    if sample_limit is not None:
        result["sample_limit"] = sample_limit
    return result
