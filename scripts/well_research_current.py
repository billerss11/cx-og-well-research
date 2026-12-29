"""Standalone queries that mirror the current CX O&G application."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

import duckdb
import pandas as pd
from rapidfuzz import fuzz

from well_research_bhp import BHP_UNITS, bhp_metric_values, bhp_source_units
from well_research_casing import (
    build_apd_casing,
    build_casing_comparison,
    build_global_casing_search,
    build_war_casing,
)
from well_research_config import DATASET_CATALOG, DATASETS, DEFAULT_MD_SPACING_FT
from well_research_core import (
    ResearchDataError,
    columns_sql,
    dataset_columns,
    date_range,
    duckdb_df,
    norm_api,
    parquet_path,
    parquet_sql,
    query_api_dataset,
    read_dataset,
    to_jsonable,
    top_rows,
)
from well_research_msl import coordinate_columns, nearby_platform_sql, platform_distance_sql
from well_research_decom import build_decom_research
from well_research_dossier import build_dossier as build_legacy_dossier
from well_research_evidence import build_field_audit
from well_research_lease import build_lease_information
from well_research_production import build_completion_reconciliation


SEARCH_SORT_FIELDS = {
    "api_well_number": '"API well number"',
    "well_name": '"Well name"',
    "operator": '"Operator"',
    "field": '"Field"',
    "lease": '"Lease"',
    "area": '"Area"',
    "block": '"Block"',
    "platform": '"Platform"',
    "status": '"Status"',
}

def _structured_filter_conditions(
    filters: dict[str, str | None] | None,
) -> tuple[list[str], list[str]]:
    active = {
        key: value.strip()
        for key, value in (filters or {}).items()
        if value and value.strip()
    }
    conditions: list[str] = []
    parameters: list[str] = []
    for key, expression in (
        ("operator", "b.COMPANY_NAME"),
        (
            "field",
            "COALESCE(NULLIF(b.\"OPERATOR FIELD\", ''), NULLIF(b.FIELD, ''), b.BOTM_FLD_NAME_CD)",
        ),
        ("platform", "platforms.platform"),
    ):
        value = active.get(key)
        if value:
            conditions.append(
                f"STRPOS(LOWER(COALESCE({expression}, '')), LOWER(?)) > 0"
            )
            parameters.append(value)
    status = active.get("status")
    if status:
        conditions.append(
            "LOWER(TRIM(COALESCE(b.BOREHOLE_STAT_CD, ''))) = LOWER(TRIM(?))"
        )
        parameters.append(status)
    for key, expression in (
        ("area", "COALESCE(NULLIF(b.AREA, ''), b.BOTM_AREA_CODE)"),
        ("block", "COALESCE(NULLIF(b.BLOCK, ''), b.BOTM_BLOCK_NUMBER)"),
        ("lease", "COALESCE(NULLIF(b.LEASE, ''), b.BOTM_LEASE_NUMBER)"),
    ):
        value = active.get(key)
        if value:
            conditions.append(
                "REGEXP_REPLACE("
                f"UPPER(TRIM(COALESCE({expression}, ''))), "
                "'[^A-Z0-9]', '', 'g'"
                ") = REGEXP_REPLACE("
                "UPPER(TRIM(?)), '[^A-Z0-9]', '', 'g'"
                ")"
            )
            parameters.append(value)
    return conditions, parameters


def _where(conditions: list[str]) -> str:
    return "WHERE " + " AND ".join(conditions) if conditions else ""


RAW_DATASETS = {
    "boreholes": ("boreholes", "API_WELL_NUMBER"),
    "war_main": ("war_main", "API_WELL_NUMBER"),
    "war_remarks": ("war_text", None),
    "apd_main": ("apd_main", "API_WELL_NUMBER"),
    "permit_attachments": ("attachments", "API_WELL_NUMBER"),
    "frs_files": ("frs", "API"),
    "trajectory_points": ("points", "API Number"),
    "trajectory_azimuth": ("azimuth", "API Number"),
    "bhp_surveys": ("bhp", "API_WELL_NUMBER"),
    "eor_main": ("eor_main", "API_WELL_NUMBER"),
    "eor_completions": ("eor_completions", None),
    "hydrocarbon_intervals": ("eor_hydrocarbon_intervals", None),
    "geological_markers": ("eor_geomarkers", None),
    "perforations": ("eor_perf", None),
    "war_casing_summary": ("war_tubular", None),
    "war_casing_properties": ("war_tubular_prop", None),
    "open_hole_runs": ("open_hole_runs", None),
    "open_hole_tools": ("open_hole_tools", None),
    "apd_casing_intervals": ("apd_casing_intervals", None),
    "apd_casing_sections": ("apd_casing_sections", None),
    "applications_apm": ("apm_applications", "api_well_number"),
    "application_events": ("apm_events", "api_well_number"),
    "application_documents": ("application_attachments", "api_well_number"),
    "api_changes": ("api_changes", "API_WELL_NUMBER"),
    "directional_surveys": ("directional_surveys", "API_WELL_NUMBER"),
    "well_potential_tests": ("well_potential_tests", "API_WELL_NUMBER"),
}

BHP_RECORD_ID_SQL = """
    'BHP:' || MD5(CONCAT_WS(
        '|',
        COALESCE(CAST(FIELD_NAME_CODE AS VARCHAR), ''),
        COALESCE(CAST(LEASE_NUMBER AS VARCHAR), ''),
        COALESCE(CAST(COMPLETION_NAME AS VARCHAR), ''),
        COALESCE(CAST(API_WELL_NUMBER AS VARCHAR), ''),
        COALESCE(CAST(RESERVOIR_NAME AS VARCHAR), ''),
        COALESCE(CAST(BHTST_DATE AS VARCHAR), ''),
        COALESCE(CAST(SI_TIME AS VARCHAR), ''),
        COALESCE(CAST(BHTST_TEMP AS VARCHAR), ''),
        COALESCE(CAST(BHTST_SI_PRSS AS VARCHAR), ''),
        COALESCE(CAST(BHTST_MD AS VARCHAR), ''),
        COALESCE(CAST(BHTST_TVD AS VARCHAR), ''),
        COALESCE(CAST(BHTST_PRESSURE AS VARCHAR), ''),
        COALESCE(CAST(REMARK AS VARCHAR), ''),
        COALESCE(CAST(REGION_CODE AS VARCHAR), '')
    ))
"""


def _require(data_dir: Path, key: str) -> Path:
    path = parquet_path(data_dir, key)
    if not path.is_file():
        raise ResearchDataError(f"Required dataset is unavailable: {path}")
    return path


def _records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    return to_jsonable(frame.where(pd.notna(frame), None).to_dict(orient="records"))


def _gdb_property_rows(
    data_dir: Path,
    geodatabase: str,
    layer: str,
) -> tuple[list[dict[str, Any]] | None, list[str]]:
    """Read source attributes only. Fiona geometry objects are never requested."""
    path = data_dir / "unzipped" / f"{geodatabase}.gdb"
    if not path.is_dir():
        return None, [
            f"Missing optional asset source: {path}; using Parquet enrichment where available."
        ]
    try:
        import fiona

        with fiona.open(path, layer=layer, ignore_geometry=True) as source:
            rows = [to_jsonable(dict(feature["properties"])) for feature in source]
        return rows, []
    except Exception as exc:
        return None, [
            f"Asset source unavailable: {path} ({exc}); using Parquet enrichment where available."
        ]


def _asset_key(value: Any) -> str:
    if value is None:
        return ""
    try:
        number = float(value)
        if number.is_integer():
            return str(int(number))
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def _count(data_dir: Path, key: str, columns: tuple[str, ...] = ()) -> int | None:
    path = parquet_path(data_dir, key)
    if not path.is_file():
        return None
    frame = duckdb_df(
        f"SELECT COUNT(*) AS count FROM (SELECT {columns_sql(list(columns))} FROM {parquet_sql(data_dir, key)})"
    )
    return int(frame.iloc[0]["count"])


def coverage(data_dir: Path, keys: Iterable[str]) -> list[dict[str, Any]]:
    rows = []
    for key in dict.fromkeys(keys):
        spec = DATASET_CATALOG[key]
        try:
            # A readable file can still lack the columns needed for enrichment.
            count = _count(data_dir, key, spec["required_columns"] if not spec["required"] else ())
            status = "available" if count is not None else "missing"
        except (duckdb.Error, OSError):
            if spec["required"]:
                raise
            count, status = None, "unavailable"
        rows.append(
            {
                "source": spec["filename"],
                "family": spec["family"],
                "record_count": count,
                "status": status,
                "required": bool(spec["required"]),
            }
        )
    return rows


def provenance(
    keys: Iterable[str],
    source_family: str,
    join_identifier: str,
    *,
    units: dict[str, str] | None = None,
    derived_fields: dict[str, str] | None = None,
) -> dict[str, Any]:
    ordered = list(dict.fromkeys(keys))
    return {
        "datasets": [DATASETS[key] for key in ordered],
        "source_family": source_family,
        "join_identifier": join_identifier,
        "units": units or {},
        "derived_fields": derived_fields or {},
    }


def _search_terms(query: str) -> list[str]:
    unique = {}
    for part in re.split(r"[,\r\n]+", query):
        term = part.strip()
        if term:
            unique.setdefault(term.casefold(), term)
    if len(unique) > 30:
        raise ValueError("Enter no more than 30 search terms")
    return list(unique.values())


def _fuzzy_score(term: str, text: str, partial: bool, threshold: int) -> float:
    if partial and term in text:
        return 100.0
    scorer = fuzz.partial_ratio if partial and len(text) >= len(term) else fuzz.ratio
    return scorer(term, text, score_cutoff=threshold)


def _evidence_pattern(terms: list[str]) -> str:
    alternatives = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    return rf"(?i)(^|[^0-9A-Za-z_])(?:{alternatives})([^0-9A-Za-z_]|$)"


def _match_snippet(text: str, terms: list[str], *, exact: bool) -> str:
    context, max_windows = (80, 2) if exact else (180, 3)
    matches = []
    for term in terms:
        pattern = _evidence_pattern([term]) if exact else "(?i)" + re.escape(term)
        for match in re.finditer(pattern, text):
            index = match.start() + (len(match.group(1)) if exact else 0)
            matches.append((index, index + len(term)))
    if not matches:
        return text[:420 if exact else 360]
    windows = []
    for start, end in sorted(matches):
        start = max(0, start - context)
        end = min(len(text), end + context)
        if windows and start <= windows[-1][1]:
            windows[-1][1] = max(windows[-1][1], end)
        else:
            windows.append([start, end])
    snippet = " ".join(("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")
                       for start, end in windows[:max_windows])
    return snippet[:420] if exact else snippet


def _well_projection(data_dir: Path, where_sql: str = "") -> str:
    lat, lon = coordinate_columns(data_dir, "boreholes")
    platform_lat, _ = coordinate_columns(data_dir, "structures")
    join = "FALSE" if "NULL::DOUBLE" in (lat, platform_lat) else nearby_platform_sql("b", "s")
    return f"""
        WITH platform_links AS (
            SELECT
                b.API_WELL_NUMBER,
                STRING_AGG(
                    DISTINCT COALESCE(
                        NULLIF(TRIM(s.STRUCTURE_NAME), ''),
                        'Structure ' || TRIM(s.STRUCTURE_NUMBER)
                    ),
                    ', '
                    ORDER BY COALESCE(
                        NULLIF(TRIM(s.STRUCTURE_NAME), ''),
                        'Structure ' || TRIM(s.STRUCTURE_NUMBER)
                    )
                ) AS platform,
                STRING_AGG(
                    DISTINCT CONCAT_WS(
                        ' ',
                        s.STRUCTURE_NAME,
                        s.STRUCTURE_NUMBER,
                        s.COMPLEX_ID_NUM
                    ),
                    ' '
                ) AS platform_search
            FROM {parquet_sql(data_dir, "boreholes")} AS b
            JOIN {parquet_sql(data_dir, "structures")} AS s
              ON {join}
            GROUP BY b.API_WELL_NUMBER
        )
        SELECT
            b.API_WELL_NUMBER AS "API well number",
            NULLIF(TRIM(CONCAT_WS(' ', b.WELL_NAME, b.WELL_NAME_SUFFIX)), '')
                AS "Well name",
            b.COMPANY_NAME AS "Operator",
            COALESCE(NULLIF(b."OPERATOR FIELD", ''), NULLIF(b.FIELD, ''), b.BOTM_FLD_NAME_CD)
                AS "Field",
            COALESCE(NULLIF(b.LEASE, ''), b.BOTM_LEASE_NUMBER) AS "Lease",
            COALESCE(NULLIF(b.AREA, ''), b.BOTM_AREA_CODE) AS "Area",
            COALESCE(NULLIF(b.BLOCK, ''), b.BOTM_BLOCK_NUMBER) AS "Block",
            platforms.platform AS "Platform",
            platforms.platform_search AS "_platform_search",
            b.BOREHOLE_STAT_CD AS "Status",
            b.WATER_DEPTH AS "Water depth (ft)",
            strftime(try_cast(b.WELL_SPUD_DATE AS DATE), '%Y-%m-%d') AS "Spud date",
            strftime(try_cast(b.TOTAL_DEPTH_DATE AS DATE), '%Y-%m-%d') AS "Total depth date",
            {lat} AS "Surface latitude",
            {lon} AS "Surface longitude",
            b.WELL_NAME AS "_base_well_name",
            b.WELL_NAME_SUFFIX AS "_well_name_suffix",
            b.FIELD AS "_field_name",
            b."OPERATOR FIELD" AS "_operator_field_name",
            b.BOTM_FLD_NAME_CD AS "_bottom_field_code",
            b.LEASE AS "_lease_number",
            b.AREA AS "_area_code",
            b.BLOCK AS "_block_number",
            b.SURF_LEASE_NUMBER AS "_surface_lease_number",
            b.SURF_AREA_CODE AS "_surface_area_code",
            b.SURF_BLOCK_NUMBER AS "_surface_block_number",
            b.BOTM_LEASE_NUMBER AS "_bottom_lease_number",
            b.BOTM_AREA_CODE AS "_bottom_area_code",
            b.BOTM_BLOCK_NUMBER AS "_bottom_block_number"
        FROM {parquet_sql(data_dir, "boreholes")} AS b
        LEFT JOIN platform_links AS platforms USING (API_WELL_NUMBER)
        {where_sql}
    """


def _paged_wells(
    data_dir: Path,
    where_sql: str,
    parameters: list[Any],
    *,
    page: int,
    page_size: int,
    sort_by: str,
    sort_direction: str,
    exact_api: list[str] | None = None,
) -> dict[str, Any]:
    projection = _well_projection(data_dir, where_sql)
    direction = "DESC" if sort_direction == "desc" else "ASC"
    sort = SEARCH_SORT_FIELDS[sort_by]
    frame = duckdb_df(
        f"""
        SELECT *, COUNT(*) OVER() AS _total_count
        FROM ({projection}) AS wells
        ORDER BY {sort} {direction} NULLS LAST, "API well number" ASC
        LIMIT ? OFFSET ?
        """,
        [*parameters, page_size, (page - 1) * page_size],
    )
    total = int(frame.iloc[0]["_total_count"]) if not frame.empty else 0
    if frame.empty and page > 1:
        total = int(duckdb_df(f"SELECT COUNT(*) AS n FROM ({projection}) AS wells", parameters).iloc[0]["n"])
    if "_total_count" in frame:
        frame = frame.drop(columns=["_total_count"])
    hidden_columns = [column for column in frame.columns if str(column).startswith("_")]
    if hidden_columns:
        frame = frame.drop(columns=hidden_columns)
    from well_research_well_context import well_data_coverage

    rows = _records(frame)
    coverage_by_api = well_data_coverage(data_dir, [str(row["API well number"]) for row in rows])
    for row in rows:
        row["Data coverage"] = coverage_by_api.get(str(row["API well number"]))
    result = {
        "rows": rows,
        "page": page,
        "page_size": page_size,
        "total_count": total,
    }
    if exact_api and len(exact_api) > 1:
        all_matches = duckdb_df(f'SELECT "API well number" FROM ({projection}) AS wells', parameters)
        matched = set(all_matches["API well number"].astype(str))
        result["exact_api_batch"] = {
            "requested": exact_api,
            "matched": [api for api in exact_api if api in matched],
            "not_returned": [api for api in exact_api if api not in matched],
        }
    return result


def search_wells(
    data_dir: Path,
    query: str,
    *,
    page: int = 1,
    page_size: int = 25,
    sort_by: str = "api_well_number",
    sort_direction: str = "asc",
    match_mode: str = "exact",
    threshold: int = 90,
    partial: bool = True,
    filters: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    for key in ("boreholes", "structures"):
        _require(data_dir, key)
    terms = _search_terms(query)
    filters_sql, args = _structured_filter_conditions(filters)
    checks = ["b.API_WELL_NUMBER IS NOT NULL AND TRIM(b.API_WELL_NUMBER) <> ''"]
    exact_api = terms if all(t.isdigit() and len(t) == 12 for t in terms) else []
    if exact_api:
        checks.append("TRIM(b.API_WELL_NUMBER) IN (SELECT unnest(?::VARCHAR[]))")
        args = [exact_api, *args]
    elif terms and match_mode == "fuzzy":
        fields = [
            "API well number", "Well name", "Operator", "_base_well_name", "_well_name_suffix",
            "_field_name", "_operator_field_name", "_bottom_field_code", "_lease_number",
            "_area_code", "_block_number", "Status", "_platform_search",
        ]
        # A fuzzy match need not share three consecutive characters with any query term.
        folded = [t.casefold() for t in terms]
        candidates = duckdb_df(_well_projection(data_dir))
        matches = []
        for row in candidates[fields].itertuples(index=False, name=None):
            if any(_fuzzy_score(term, str(value).casefold(), partial, threshold) >= threshold
                   for value in row if value is not None and pd.notna(value) and value != ""
                   for term in folded):
                matches.append(row[0])
        checks.append("b.API_WELL_NUMBER IN (SELECT unnest(?::VARCHAR[]))")
        args = [matches, *args]
    elif terms:
        fields = [
            "b.API_WELL_NUMBER", "CONCAT_WS(' ', b.WELL_NAME, b.WELL_NAME_SUFFIX)", "b.COMPANY_NAME",
            "b.FIELD", 'b."OPERATOR FIELD"', "b.BOTM_FLD_NAME_CD", "b.LEASE", "b.AREA", "b.BLOCK",
            "b.SURF_LEASE_NUMBER", "b.SURF_AREA_CODE", "b.SURF_BLOCK_NUMBER",
            "b.BOTM_LEASE_NUMBER", "b.BOTM_AREA_CODE", "b.BOTM_BLOCK_NUMBER", "platforms.platform_search",
        ]
        predicates = [f"contains(lower({field}), lower(?))" for field in fields for _ in terms]
        checks.append("(" + " OR ".join(predicates) + ")")
        args = terms * len(fields) + args
    return _paged_wells(data_dir, _where(checks + filters_sql), args, page=page, page_size=page_size,
                        sort_by=sort_by, sort_direction=sort_direction, exact_api=exact_api)


def _evidence_rows(
    data_dir: Path,
    terms: list[str],
    *,
    match_mode: str,
    threshold: int,
    partial: bool,
    api_well_number: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    for key in ("boreholes", "war_main", "war_text", "attachments"):
        _require(data_dir, key)
    if not terms:
        return {"war": [], "attachments": []}
    fuzzy = match_mode == "fuzzy"
    folded = [term.casefold() for term in terms]

    def score(text: str) -> float:
        haystack = text.casefold()
        best = 0.0
        for term in folded:
            best = max(best, _fuzzy_score(term, haystack, partial, threshold))
            if best == 100:
                break
        return best

    def matched(sql, field, api_field, *, grouped=False):
        # Score every candidate before filtering and stream only matching rows.
        params = []
        condition = f"trim(coalesce({field}, '')) <> ''"
        if api_well_number:
            condition += f" AND {api_field} = ?"
            params.append(api_well_number)
        if fuzzy:
            condition += f" AND evidence_score({field}) >= ?"
            params.append(threshold)
        else:
            condition += f" AND regexp_matches({field}, ?)"
            params.append(_evidence_pattern(terms))
        query = sql + " WHERE " + condition + (" GROUP BY ALL" if grouped else "")
        rows = []
        with duckdb.connect() as db:
            if fuzzy:
                db.create_function("evidence_score", score, ["VARCHAR"], "DOUBLE")
            with db.sql(query, params=params).to_arrow_reader(batch_size=512) as reader:
                for batch in reader:
                    for row in batch.to_pylist():
                        if fuzzy:
                            row["match_score"] = round(row["match_score"], 1)
                        if not grouped:
                            row["match_text"] = _match_snippet(row["match_text"], terms, exact=not fuzzy)
                        rows.append(to_jsonable(row))
        return rows

    war_score = ", evidence_score(remarks.TEXT_REMARK) AS match_score" if fuzzy else ""
    file_score = ", evidence_score(attachment.ATT_NAME) AS match_score" if fuzzy else ""
    war_rows = matched(f"""
        SELECT DISTINCT
            main.API_WELL_NUMBER AS api_well_number,
            NULLIF(TRIM(CONCAT_WS(' ', borehole.WELL_NAME, borehole.WELL_NAME_SUFFIX)), '')
                AS well_name,
            COALESCE(borehole.COMPANY_NAME, main.BUS_ASC_NAME) AS operator_name,
            borehole."OPERATOR FIELD" AS field_name,
            main.SN_WAR AS report_id,
            main.WAR_START_DT AS start_date,
            main.WAR_END_DT AS end_date,
            remarks.TEXT_REMARK AS match_text{war_score}
        FROM {parquet_sql(data_dir, "war_text")} remarks
        JOIN {parquet_sql(data_dir, "war_main")} main USING (SN_WAR)
        LEFT JOIN {parquet_sql(data_dir, "boreholes")} borehole
          ON main.API_WELL_NUMBER = borehole.API_WELL_NUMBER
        """, "remarks.TEXT_REMARK", "main.API_WELL_NUMBER")
    attachment_rows = matched(f"""
        SELECT
            attachment.API_WELL_NUMBER AS api_well_number,
            NULLIF(TRIM(CONCAT_WS(' ', borehole.WELL_NAME, borehole.WELL_NAME_SUFFIX)), '')
                AS well_name,
            COALESCE(borehole.COMPANY_NAME, attachment.BUS_ASC_NAME) AS operator_name,
            borehole."OPERATOR FIELD" AS field_name,
            attachment.ATT_NAME AS attachment_name,
            attachment.ATT_EXTENSION AS attachment_extension,
            attachment.BUS_ASC_NAME AS business_association,
            attachment.Source AS source,
            COUNT(*) AS duplicate_count{file_score}
        FROM {parquet_sql(data_dir, "attachments")} attachment
        LEFT JOIN {parquet_sql(data_dir, "boreholes")} borehole
          ON attachment.API_WELL_NUMBER = borehole.API_WELL_NUMBER
        """, "attachment.ATT_NAME", "attachment.API_WELL_NUMBER", grouped=True)
    if fuzzy:
        for rows, key in ((war_rows, "match_text"), (attachment_rows, "attachment_name")):
            rows.sort(key=lambda row: (-row["match_score"], row["api_well_number"], str(row.get(key) or "")))
    else:
        war_rows.sort(key=lambda row: (str(row.get("start_date") or ""), str(row.get("report_id") or "")),
                      reverse=True)
        attachment_rows.sort(key=lambda row: (row["api_well_number"], str(row.get("attachment_name") or ""),
                                             str(row.get("source") or "")))
    return {"war": war_rows, "attachments": attachment_rows}


def _group_evidence(
    matches: dict[str, list[dict[str, Any]]],
    *,
    fuzzy: bool,
    sort_by: str,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for kind, source_rows in (("war", matches["war"]), ("attachments", matches["attachments"])):
        for row in source_rows:
            api = str(row["api_well_number"])
            group = grouped.setdefault(
                api,
                {
                    "api_well_number": api,
                    "well_name": row.get("well_name"),
                    "operator_name": row.get("operator_name"),
                    "field_name": row.get("field_name"),
                    "_war": [],
                    "_attachments": [],
                },
            )
            for key in ("well_name", "operator_name", "field_name"):
                if row.get(key) and (not group.get(key) or (not fuzzy and row[key] > group[key])):
                    group[key] = row[key]
            group[f"_{kind}"].append(row)
    rows = []
    for group in grouped.values():
        war = group.pop("_war")
        attachments = group.pop("_attachments")
        dates = [
            str(row.get("end_date") or row.get("start_date"))
            for row in war
            if row.get("end_date") or row.get("start_date")
        ]
        scores = [
            float(row["match_score"])
            for row in [*war, *attachments]
            if row.get("match_score") is not None
        ]
        group.update(
            {
                "war_match_count": len(war),
                "attachment_match_count": len(attachments),
                "total_match_count": len(war) + len(attachments),
                "latest_war_date": max(dates) if dates else None,
                "best_match_score": max(scores) if scores else None,
                "war_previews": war[:3],
                "attachment_previews": attachments[:3],
            }
        )
        rows.append(group)
    if sort_by == "recent":
        key = lambda row: (
            row["latest_war_date"] or "",
            row["total_match_count"],
            row["api_well_number"],
        )
    elif fuzzy:
        key = lambda row: (
            row["best_match_score"] or 0,
            row["total_match_count"],
            row["latest_war_date"] or "",
            row["api_well_number"],
        )
    else:
        key = lambda row: (
            row["total_match_count"],
            row["latest_war_date"] or "",
            row["api_well_number"],
        )
    rows.sort(key=key, reverse=True)
    return rows


def search_evidence(
    data_dir: Path,
    query: str,
    *,
    page: int = 1,
    page_size: int = 25,
    match_mode: str = "exact",
    threshold: int = 90,
    partial: bool = True,
    sort_by: str = "matches",
) -> dict[str, Any]:
    terms = _search_terms(query)
    matches = _evidence_rows(
        data_dir,
        terms,
        match_mode=match_mode,
        threshold=threshold,
        partial=partial,
    ) if terms else {"war": [], "attachments": []}
    grouped = _group_evidence(matches, fuzzy=match_mode == "fuzzy", sort_by=sort_by)
    offset = (page - 1) * page_size
    return {
        "rows": grouped[offset : offset + page_size],
        "page": page,
        "page_size": page_size,
        "total_count": len(grouped),
        "match_totals": {
            "distinct_wells": len(grouped),
            "distinct_war_matches": len(matches["war"]),
            "raw_attachment_rows": sum(
                int(row.get("duplicate_count") or 1)
                for row in matches["attachments"]
            ),
            "collapsed_attachment_rows": len(matches["attachments"]),
        },
    }


def evidence_detail(
    data_dir: Path,
    query: str,
    api_well_number: str,
    *,
    war_page: int = 1,
    attachment_page: int = 1,
    page_size: int = 25,
    match_mode: str = "exact",
    threshold: int = 90,
    partial: bool = True,
) -> dict[str, Any]:
    terms = _search_terms(query)
    matches = _evidence_rows(
        data_dir,
        terms,
        match_mode=match_mode,
        threshold=threshold,
        partial=partial,
        api_well_number=api_well_number,
    ) if terms else {"war": [], "attachments": []}

    def page_rows(rows: list[dict[str, Any]], page: int) -> dict[str, Any]:
        page = min(page, max(1, (len(rows) + page_size - 1) // page_size))
        offset = (page - 1) * page_size
        return {
            "rows": rows[offset : offset + page_size],
            "page": page,
            "page_size": page_size,
            "total_count": len(rows),
        }

    return {
        "api_well_number": api_well_number,
        "war": page_rows(matches["war"], war_page),
        "attachments": page_rows(matches["attachments"], attachment_page),
    }


def field_options(data_dir: Path) -> list[dict[str, Any]]:
    for key in ("boreholes", "azimuth"):
        _require(data_dir, key)
    return _records(
        duckdb_df(
            f"""
            WITH trajectory_counts AS (
                SELECT "API Number" AS api_well_number, COUNT(*) AS source_station_count
                FROM {parquet_sql(data_dir, "azimuth")}
                WHERE "API Number" IS NOT NULL
                GROUP BY "API Number"
            )
            SELECT
                TRIM(borehole.FIELD) AS field_code,
                COALESCE(
                    MIN(NULLIF(TRIM(borehole."OPERATOR FIELD"), '')),
                    TRIM(borehole.FIELD)
                ) AS name,
                COUNT(DISTINCT borehole.API_WELL_NUMBER) AS recorded_well_count,
                COUNT(DISTINCT trajectory.api_well_number) AS trajectory_well_count,
                COALESCE(SUM(trajectory.source_station_count), 0) AS source_station_count
            FROM {parquet_sql(data_dir, "boreholes")} borehole
            LEFT JOIN trajectory_counts trajectory
              ON borehole.API_WELL_NUMBER = trajectory.api_well_number
            WHERE TRIM(COALESCE(borehole.FIELD, '')) <> ''
            GROUP BY TRIM(borehole.FIELD)
            ORDER BY name, field_code
            """
        )
    )


def _resolve_fields(data_dir: Path, requested: list[str]) -> tuple[list[str], list[str]]:
    options = field_options(data_dir)
    by_code = {str(row["field_code"]).casefold(): str(row["field_code"]) for row in options}
    by_name: dict[str, list[str]] = defaultdict(list)
    for row in options:
        by_name[str(row["name"]).casefold()].append(str(row["field_code"]))
    resolved: list[str] = []
    missing: list[str] = []
    for value in dict.fromkeys(item.strip() for item in requested if item.strip()):
        key = value.casefold()
        code = by_code.get(key)
        if code is None and len(by_name.get(key, [])) == 1:
            code = by_name[key][0]
        if code is None:
            missing.append(value)
        elif code not in resolved:
            resolved.append(code)
    return resolved, missing


def compare_fields(data_dir: Path, requested: list[str], sample_limit: int) -> dict[str, Any]:
    resolved, missing = _resolve_fields(data_dir, requested)
    if not resolved:
        return {"fields": [], "missing_fields": missing, "totals": {}, "wells": [], "structures": []}
    placeholders = ", ".join("?" for _ in resolved)
    wells = duckdb_df(
        f"""
        SELECT
            API_WELL_NUMBER AS api_well_number,
            NULLIF(TRIM(CONCAT_WS(' ', WELL_NAME, WELL_NAME_SUFFIX)), '') AS well_name,
            COMPANY_NAME AS operator,
            TRIM("OPERATOR FIELD") AS field_name,
            TRIM(FIELD) AS field_code,
            WELL_TYPE_CODE AS well_type,
            BOREHOLE_STAT_CD AS status,
            WATER_DEPTH AS water_depth_ft
        FROM {parquet_sql(data_dir, "boreholes")}
        WHERE UPPER(TRIM(FIELD)) IN ({placeholders})
        ORDER BY field_name, api_well_number
        """,
        [value.upper() for value in resolved],
    )
    trajectory = duckdb_df(
        f"""
        SELECT
            survey."API Number" AS api_well_number,
            COUNT(*) AS station_count,
            MIN(survey.MD) AS first_md_ft,
            MAX(survey.MD) AS final_md_ft,
            MAX(survey.TVD) AS max_tvd_ft,
            MAX(survey."Deviation Angle") AS max_inclination_deg
        FROM {parquet_sql(data_dir, "azimuth")} survey
        JOIN {parquet_sql(data_dir, "boreholes")} borehole
          ON survey."API Number" = borehole.API_WELL_NUMBER
        WHERE UPPER(TRIM(borehole.FIELD)) IN ({placeholders})
        GROUP BY survey."API Number"
        """,
        [value.upper() for value in resolved],
    )
    structures = duckdb_df(
        f"""
        SELECT
            FIELD_NAME_CODE AS field_code,
            STRUCTURE_NAME AS structure_name,
            STRUCTURE_NUMBER AS structure_number,
            STRUC_TYPE_CODE AS structure_type,
            BUS_ASC_NAME AS operator,
            COMPLEX_ID_NUM AS complex_id,
            INSTALL_DATE AS install_date,
            REMOVAL_DATE AS removal_date,
            WATER_DEPTH AS water_depth_ft
        FROM {parquet_sql(data_dir, "structures")}
        WHERE UPPER(TRIM(FIELD_NAME_CODE)) IN ({placeholders})
        ORDER BY field_code, structure_name, structure_number
        """,
        [value.upper() for value in resolved],
    )
    merged = wells.merge(trajectory, how="left", on="api_well_number")
    options = [row for row in field_options(data_dir) if row["field_code"] in resolved]
    return {
        "fields": options,
        "missing_fields": missing,
        "totals": {
            "recorded_well_count": int(len(wells)),
            "trajectory_well_count": int(trajectory["api_well_number"].nunique()) if not trajectory.empty else 0,
            "missing_trajectory_count": int(len(wells) - trajectory["api_well_number"].nunique())
            if not trajectory.empty
            else int(len(wells)),
            "source_station_count": int(trajectory["station_count"].sum()) if not trajectory.empty else 0,
            "structure_count": int(len(structures)),
        },
        "wells": top_rows(merged, None, sample_limit),
        "structures": top_rows(structures, None, sample_limit),
    }


def field_leases(data_dir: Path, requested: list[str], sample_limit: int) -> dict[str, Any]:
    resolved, missing = _resolve_fields(data_dir, requested)
    if not resolved:
        return {"fields": [], "missing_fields": missing, "relationships": []}
    placeholders = ", ".join("?" for _ in resolved)
    frame = duckdb_df(
        f"""
        SELECT DISTINCT
            TRIM(FIELD) AS field_code,
            TRIM("OPERATOR FIELD") AS field_name,
            COALESCE(NULLIF(TRIM(BOTM_LEASE_NUMBER), ''), TRIM(LEASE))
                AS lease_number,
            COALESCE(NULLIF(TRIM(BOTM_AREA_CODE), ''), TRIM(AREA)) AS area_code,
            COALESCE(NULLIF(TRIM(BOTM_BLOCK_NUMBER), ''), TRIM(BLOCK)) AS block_number,
            COUNT(DISTINCT API_WELL_NUMBER) OVER (
                PARTITION BY
                    TRIM(FIELD),
                    COALESCE(NULLIF(TRIM(BOTM_LEASE_NUMBER), ''), TRIM(LEASE)),
                    COALESCE(NULLIF(TRIM(BOTM_AREA_CODE), ''), TRIM(AREA)),
                    COALESCE(NULLIF(TRIM(BOTM_BLOCK_NUMBER), ''), TRIM(BLOCK))
            ) AS well_count
        FROM {parquet_sql(data_dir, "boreholes")}
        WHERE UPPER(TRIM(FIELD)) IN ({placeholders})
        ORDER BY field_code, lease_number, area_code, block_number
        """,
        [value.upper() for value in resolved],
    )
    return {
        "fields": resolved,
        "missing_fields": missing,
        "relationship_count": int(len(frame)),
        "relationships": top_rows(frame, None, sample_limit),
    }


def _production_stream_rows(data_dir: Path, api_well_numbers: list[str]) -> pd.DataFrame:
    _require(data_dir, "production")
    _require(data_dir, "boreholes")
    placeholders = ", ".join("?" for _ in api_well_numbers)
    return duckdb_df(
        f"""
        WITH metadata AS (
            SELECT
                API_WELL_NUMBER AS api_well_number,
                NULLIF(TRIM(CONCAT_WS(' ', WELL_NAME, WELL_NAME_SUFFIX)), '') AS well_name,
                COMPANY_NAME AS operator_name
            FROM {parquet_sql(data_dir, "boreholes")}
            WHERE API_WELL_NUMBER IN ({placeholders})
        ),
        grouped AS (
            SELECT
                CAST("Api Well Number" AS VARCHAR) AS api_well_number,
                CAST("Production Date" AS DATE) AS production_date,
                NULLIF(TRIM("Completion Name"), '') AS completion_name,
                NULLIF(TRIM("Production Interval Code"), '') AS production_interval_code,
                NULLIF(TRIM("Product Code"), '') AS product_code,
                SUM(COALESCE("Monthly Oil Volume", 0)) AS oil_bbl,
                SUM(COALESCE("Monthly Gas Volume", 0)) AS gas_mcf,
                SUM(COALESCE("Monthly Water Volume", 0)) AS water_bbl,
                MAX("Days On Prod") AS days_on_production,
                DAY(LAST_DAY("Production Date")) AS calendar_days
            FROM {parquet_sql(data_dir, "production")}
            WHERE CAST("Api Well Number" AS VARCHAR) IN ({placeholders})
            GROUP BY
                CAST("Api Well Number" AS VARCHAR),
                "Production Date",
                NULLIF(TRIM("Completion Name"), ''),
                NULLIF(TRIM("Production Interval Code"), ''),
                NULLIF(TRIM("Product Code"), '')
        )
        SELECT
            grouped.*,
            metadata.well_name,
            metadata.operator_name
        FROM grouped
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


def production_comparison(
    data_dir: Path,
    api_well_numbers: list[str],
    group_by: str,
    sample_limit: int | None = None,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    trim_inactive: bool = False,
) -> dict[str, Any]:
    from well_research_production_queries import production_comparison as query
    return query(
        data_dir, api_well_numbers, group_by, sample_limit,
        date_from=date_from, date_to=date_to, trim_inactive=trim_inactive,
    )


def search_approvals(
    data_dir: Path,
    *,
    page: int = 1,
    page_size: int = 50,
    query: str | None = None,
    asset_type: str | None = None,
    asset_identifier: str | None = None,
    business_process: str | None = None,
    approval_type: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    _require(data_dir, "asset_approvals")
    # A group placeholder is not an asset identifier, even when filtering or counting.
    approved_assets = f"""
        SELECT * REPLACE (
            CASE WHEN asset_type = 'unresolved' AND asset_identifier = approval_group_id
                 THEN NULL ELSE asset_identifier END AS asset_identifier
        ) FROM {parquet_sql(data_dir, "asset_approvals")}
    """
    conditions: list[str] = []
    parameters: list[Any] = []
    if query:
        conditions.append(
            "LOWER(CONCAT_WS(' ', operator_name, short_description, regulation_number, "
            "raw_attributes, asset_identifier)) LIKE LOWER(?)"
        )
        parameters.append(f"%{query.strip()}%")
    for column, value in (
        ("asset_type", asset_type),
        ("asset_identifier", asset_identifier),
        ("business_process", business_process),
        ("approval_type", approval_type),
    ):
        if value:
            conditions.append(f"LOWER({column}) = LOWER(?)")
            parameters.append(value.strip())
    if date_from:
        conditions.append("CAST(event_date AS DATE) >= CAST(? AS DATE)")
        parameters.append(date_from)
    if date_to:
        conditions.append("CAST(event_date AS DATE) <= CAST(? AS DATE)")
        parameters.append(date_to)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    matched = duckdb_df(
        f"""
        SELECT *
        FROM ({approved_assets})
        {where}
        ORDER BY event_date DESC NULLS LAST, approval_event_id
        """,
        parameters,
    )
    rows = _records(matched)
    by_group: dict[tuple[str, int | None], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        source_row = row.get("source_row_number")
        group_key = (
            str(row["approval_group_id"]),
            int(source_row) if source_row is not None else None,
        )
        by_group[group_key].append(row)
    group_keys = sorted(
        by_group,
        key=lambda group_key: (
            max(str(row.get("event_date") or "") for row in by_group[group_key]),
            group_key[0],
            group_key[1] if group_key[1] is not None else -1,
        ),
        reverse=True,
    )
    selected_keys = group_keys[(page - 1) * page_size : page * page_size]
    linked_by_group: dict[tuple[str, int | None], list[dict[str, Any]]] = defaultdict(list)
    if selected_keys:
        selected_ids = sorted({group_id for group_id, _ in selected_keys})
        placeholders = ", ".join("?" for _ in selected_ids)
        linked = duckdb_df(
            f"""
            SELECT *
            FROM ({approved_assets})
            WHERE approval_group_id IN ({placeholders})
            ORDER BY
                event_date DESC NULLS LAST,
                approval_group_id,
                asset_type,
                asset_identifier
            """,
            selected_ids,
        )
        for row in _records(linked):
            source_row = row.get("source_row_number")
            group_key = (
                str(row["approval_group_id"]),
                int(source_row) if source_row is not None else None,
            )
            linked_by_group[group_key].append(row)
    matched_keys = {
        (row.get("approval_event_id"), row.get("source_row_number"))
        for row in rows
    }
    grouped = []
    for group_key in selected_keys:
        assets = linked_by_group.get(group_key, [])
        if not assets:
            continue
        header = assets[0]
        grouped.append(
            {
                "approval_group_id": group_key[0],
                "event_date": header.get("event_date"),
                "business_process": header.get("business_process"),
                "approval_type": header.get("approval_type"),
                "regulation_number": header.get("regulation_number"),
                "operator_number": header.get("operator_number"),
                "operator_name": header.get("operator_name"),
                "short_description": header.get("short_description"),
                "region": header.get("region"),
                "asset_count": sum(item["asset_identifier"] is not None for item in assets),
                "assets": [
                    {
                        "approval_event_id": item.get("approval_event_id"),
                        "asset_type": item.get("asset_type"),
                        "asset_identifier": item.get("asset_identifier"),
                        "link_method": item.get("link_method"),
                        "source_row_number": item.get("source_row_number"),
                        "matches_filter": (
                            item.get("approval_event_id"),
                            item.get("source_row_number"),
                        )
                        in matched_keys,
                    }
                    for item in assets
                ],
            }
        )
    return {
        "rows": grouped,
        "page": page,
        "page_size": page_size,
        "total_count": len(group_keys),
        "matching_asset_count": int(matched["asset_identifier"].count()),
    }


def approval_options(data_dir: Path) -> dict[str, list[str]]:
    _require(data_dir, "asset_approvals")
    result = {}
    for output, column in (
        ("asset_types", "asset_type"),
        ("business_processes", "business_process"),
        ("approval_types", "approval_type"),
    ):
        frame = duckdb_df(
            f"""
            SELECT DISTINCT CAST({column} AS VARCHAR) AS value
            FROM {parquet_sql(data_dir, "asset_approvals")}
            WHERE {column} IS NOT NULL AND TRIM(CAST({column} AS VARCHAR)) <> ''
            ORDER BY value
            """
        )
        result[output] = frame["value"].astype(str).tolist()
    return result


def _mixed_timestamp_sql(column: str) -> str:
    return (
        f"COALESCE(TRY_CAST({column} AS TIMESTAMP), "
        f"TRY_STRPTIME(CAST({column} AS VARCHAR), '%m/%d/%Y %I:%M:%S %p'), "
        f"TRY_STRPTIME(CAST({column} AS VARCHAR), '%m/%d/%Y'))"
    )


def well_applications(
    data_dir: Path,
    api_well_number: str,
    sample_limit: int,
    source_family: str | None = None,
) -> dict[str, Any]:
    unions: list[str] = []
    parameters: list[Any] = []
    warnings: list[str] = []
    attachments = (
        parquet_sql(data_dir, "application_attachments")
        if parquet_path(data_dir, "application_attachments").is_file()
        else None
    )
    if parquet_path(data_dir, "apd_main").is_file():
        apd_document_join = ""
        apd_document_count = "0"
        if attachments:
            apd_document_join = f"""
                LEFT JOIN (
                    SELECT parent_id, COUNT(*) AS document_count
                    FROM {attachments}
                    WHERE parent_type = 'APD'
                    GROUP BY parent_id
                ) AS documents
                  ON CAST(permit.SN_APD AS VARCHAR) = documents.parent_id
            """
            apd_document_count = "COALESCE(documents.document_count, 0)"
        unions.append(
            f"""
            WITH source AS (
                SELECT * REPLACE (
                    {_mixed_timestamp_sql("APD_STATUS_DT")} AS APD_STATUS_DT,
                    {_mixed_timestamp_sql("APD_SUB_STATUS_DT")} AS APD_SUB_STATUS_DT,
                    {_mixed_timestamp_sql("REQ_SPUD_DATE")} AS REQ_SPUD_DATE
                ), ROW_NUMBER() OVER () AS _source_order
                FROM {parquet_sql(data_dir, "apd_main")}
                WHERE CAST(API_WELL_NUMBER AS VARCHAR) = ?
            ),
            ranked AS (
                SELECT *,
                    COUNT(*) OVER (
                        PARTITION BY CAST(SN_APD AS VARCHAR)
                    ) AS source_duplicate_count,
                    ROW_NUMBER() OVER (
                        PARTITION BY CAST(SN_APD AS VARCHAR)
                        ORDER BY
                            APD_STATUS_DT DESC NULLS LAST,
                            APD_SUB_STATUS_DT DESC NULLS LAST,
                            _source_order
                    ) AS _duplicate_rank
                FROM source
            ),
            canonical AS (
                SELECT * EXCLUDE (_source_order, _duplicate_rank)
                FROM ranked
                WHERE _duplicate_rank = 1
            )
            SELECT
                CAST(permit.SN_APD AS VARCHAR) AS application_id,
                'APD' AS source_family,
                CAST(permit.PERMIT_TYPE AS VARCHAR) AS application_type,
                NULL::VARCHAR AS status_code,
                permit.APD_STATUS_DT AS status_date,
                permit.APD_SUB_STATUS_DT AS submitted_date,
                permit.REQ_SPUD_DATE AS requested_work_date,
                CAST(permit.BUS_ASC_NAME AS VARCHAR) AS operator_name,
                CAST(permit.RIG_NAME AS VARCHAR) AS rig_name,
                CAST(permit.RIG_ID_NUM AS VARCHAR) AS rig_id,
                NULL::VARCHAR AS operation_description,
                NULL::VARCHAR AS rig_type_code,
                NULL::TIMESTAMP AS abs_certificate_expiration,
                NULL::TIMESTAMP AS coast_guard_certificate_expiration,
                {apd_document_count}::BIGINT AS document_count,
                0::BIGINT AS question_count,
                0::BIGINT AS response_count,
                0::BIGINT AS resubmittal_count,
                0::BIGINT AS verbal_count,
                CAST(permit.source_duplicate_count AS BIGINT)
                    AS source_duplicate_count
            FROM canonical AS permit
            {apd_document_join}
            """
        )
        parameters.append(api_well_number)
    else:
        warnings.append(f"Missing optional dataset: {DATASETS['apd_main']}")
    if parquet_path(data_dir, "apm_applications").is_file():
        apm_document_join = ""
        apm_document_count = "application.attachment_count"
        operation = rig_name = rig_type = "NULL::VARCHAR"
        abs_expiry = cg_expiry = "NULL::TIMESTAMP"
        property_join = rig_join = ""
        # Group before the joins so repeated source rows do not multiply filings.
        if parquet_path(data_dir, "apm_main_prop").is_file():
            operation = "prop.description"
            property_join = f"""
                LEFT JOIN (
                    SELECT SN_APM::VARCHAR AS id, max(nullif(trim(APM_OP_DESC::VARCHAR), '')) AS description
                    FROM {parquet_sql(data_dir, "apm_main_prop")} GROUP BY 1
                ) prop ON prop.id = application.application_id::VARCHAR
            """
        if parquet_path(data_dir, "apm_rig_view").is_file():
            rig_name, rig_type = "rig.name", "rig.type_code"
            abs_expiry, cg_expiry = "rig.abs_expiry", "rig.cg_expiry"
            rig_join = f"""
                LEFT JOIN (
                    SELECT RIG_ID_NUM::VARCHAR AS id, max(RIG_NAME::VARCHAR) AS name,
                           max(RIG_TYPE_CODE::VARCHAR) AS type_code,
                           max(try_cast(ABS_CERT_EXPR_DT AS TIMESTAMP)) AS abs_expiry,
                           max(try_cast(CG_CERT_EXPR_DT AS TIMESTAMP)) AS cg_expiry
                    FROM {parquet_sql(data_dir, "apm_rig_view")} GROUP BY 1
                ) rig ON rig.id = application.rig_id::VARCHAR
            """
        if attachments:
            apm_document_join = f"""
                LEFT JOIN (
                    SELECT parent_id, COUNT(*) AS document_count
                    FROM {attachments}
                    WHERE parent_type = 'APM'
                    GROUP BY parent_id
                ) AS documents
                  ON CAST(application.application_id AS VARCHAR)
                     = documents.parent_id
            """
            apm_document_count = "COALESCE(documents.document_count, 0)"
        unions.append(
            f"""
            SELECT
                CAST(application.application_id AS VARCHAR) AS application_id,
                'APM' AS source_family,
                CAST(application.operation_code AS VARCHAR) AS application_type,
                CAST(application.borehole_status_code AS VARCHAR) AS status_code,
                CAST(application.application_status_date AS TIMESTAMP) AS status_date,
                CAST(application.submitted_date AS TIMESTAMP) AS submitted_date,
                CAST(application.work_commences_date AS TIMESTAMP)
                    AS requested_work_date,
                CAST(application.operator_name AS VARCHAR) AS operator_name,
                {rig_name} AS rig_name,
                CAST(application.rig_id AS VARCHAR) AS rig_id,
                {operation} AS operation_description,
                {rig_type} AS rig_type_code,
                {abs_expiry} AS abs_certificate_expiration,
                {cg_expiry} AS coast_guard_certificate_expiration,
                {apm_document_count}::BIGINT AS document_count,
                CAST(application.question_count AS BIGINT) AS question_count,
                CAST(application.response_count AS BIGINT) AS response_count,
                CAST(application.resubmittal_count AS BIGINT) AS resubmittal_count,
                CAST(application.verbal_count AS BIGINT) AS verbal_count,
                CAST(application.source_duplicate_count AS BIGINT)
                    AS source_duplicate_count
            FROM {parquet_sql(data_dir, "apm_applications")} AS application
            {apm_document_join}
            {property_join}
            {rig_join}
            WHERE CAST(application.api_well_number AS VARCHAR) = ?
            """
        )
        parameters.append(api_well_number)
    else:
        warnings.append(f"Missing optional dataset: {DATASETS['apm_applications']}")
    if not attachments:
        warnings.append(
            f"Missing optional dataset: {DATASETS['application_attachments']}"
        )
    if not unions:
        return {"records": None, "sample": [], "warnings": warnings}
    union_sql = "\nUNION ALL\n".join(f"SELECT * FROM ({query})" for query in unions)
    source_where = "WHERE LOWER(source_family) = LOWER(?)" if source_family else ""
    source_parameters = [source_family] if source_family else []
    total = duckdb_df(
        f"""
        SELECT COUNT(*) AS count
        FROM ({union_sql}) AS application
        {source_where}
        """,
        [*parameters, *source_parameters],
    )
    sample = duckdb_df(
        f"""
        SELECT * FROM ({union_sql}) AS application
        {source_where}
        ORDER BY status_date DESC NULLS LAST,
                 submitted_date DESC NULLS LAST,
                 application_id
        LIMIT ?
        """,
        [*parameters, *source_parameters, sample_limit],
    )
    return {
        "records": int(total.iloc[0]["count"]),
        "sample": _records(sample),
        "warnings": warnings,
    }


def well_documents(
    data_dir: Path,
    api_well_number: str,
    sample_limit: int,
) -> dict[str, Any]:
    unions: list[str] = []
    parameters: list[Any] = []
    warnings: list[str] = []
    if parquet_path(data_dir, "frs").is_file():
        unions.append(
            f"""
            SELECT
                CAST(DOC_ID AS VARCHAR) AS document_id,
                'FRS' AS parent_type,
                CAST(DOC_ID AS VARCHAR) AS parent_id,
                CAST(API AS VARCHAR) AS api_well_number,
                COALESCE(DOC_TYPE, CAST(DOC_ID AS VARCHAR)) AS document_name,
                CAST(FILE_EXT AS VARCHAR) AS file_extension,
                CAST(DOC_TYPE AS VARCHAR) AS business_category,
                COALESCE(
                    {_mixed_timestamp_sql("CREATED_DATE")},
                    {_mixed_timestamp_sql("RUN_DATE")}
                ) AS document_date,
                CASE
                    WHEN {_mixed_timestamp_sql("CREATED_DATE")} IS NOT NULL THEN 'CREATED_DATE'
                    WHEN document_date IS NOT NULL THEN 'RUN_DATE'
                END AS document_date_basis,
                NULL::VARCHAR AS operator_name,
                'FRS' AS source_family,
                'inventory_only' AS availability,
                CAST(FILE_SIZE AS DOUBLE) AS file_size_source,
                CAST(LEASE AS VARCHAR) AS lease_number,
                CAST(AREA AS VARCHAR) AS area,
                CAST(BLOCK AS VARCHAR) AS block
            FROM {parquet_sql(data_dir, "frs")}
            WHERE CAST(API AS VARCHAR) = ?
            """
        )
        parameters.append(api_well_number)
    else:
        warnings.append(f"Missing optional dataset: {DATASETS['frs']}")
    if parquet_path(data_dir, "application_attachments").is_file():
        unions.append(
            f"""
            SELECT
                CAST(document_id AS VARCHAR) AS document_id,
                CAST(parent_type AS VARCHAR) AS parent_type,
                CAST(parent_id AS VARCHAR) AS parent_id,
                CAST(api_well_number AS VARCHAR) AS api_well_number,
                CAST(document_name AS VARCHAR) AS document_name,
                CAST(file_extension AS VARCHAR) AS file_extension,
                CAST(business_category AS VARCHAR) AS business_category,
                CAST(document_date AS TIMESTAMP) AS document_date,
                CASE WHEN document_date IS NOT NULL THEN 'document_date' END AS document_date_basis,
                CAST(operator_name AS VARCHAR) AS operator_name,
                CAST(source_family AS VARCHAR) AS source_family,
                CAST(availability AS VARCHAR) AS availability,
                NULL::DOUBLE AS file_size_source,
                NULL::VARCHAR AS lease_number,
                NULL::VARCHAR AS area,
                NULL::VARCHAR AS block
            FROM {parquet_sql(data_dir, "application_attachments")}
            WHERE CAST(api_well_number AS VARCHAR) = ?
            """
        )
        parameters.append(api_well_number)
    else:
        warnings.append(f"Missing optional dataset: {DATASETS['application_attachments']}")
    if not unions:
        return {"records": None, "sample": [], "warnings": warnings}
    union_sql = "\nUNION ALL\n".join(f"SELECT * FROM ({query})" for query in unions)
    total = duckdb_df(
        f"SELECT COUNT(*) AS count FROM ({union_sql}) AS document",
        parameters,
    )
    sample = duckdb_df(
        f"""
        SELECT * FROM ({union_sql}) AS document
        ORDER BY document_date DESC NULLS LAST, document_id
        LIMIT ?
        """,
        [*parameters, sample_limit],
    )
    return {
        "records": int(total.iloc[0]["count"]),
        "sample": _records(sample),
        "warnings": warnings,
    }


def _paged(rows: list[dict[str, Any]], page: int, page_size: int) -> dict[str, Any]:
    offset = (page - 1) * page_size
    return {
        "rows": rows[offset : offset + page_size],
        "page": page,
        "page_size": page_size,
        "total_count": len(rows),
    }


def _rig_register(data_dir: Path, rows: list[dict]) -> dict[str, dict] | None:
    """Link integral APM rig IDs to a unique registry row without changing filing evidence."""
    if not parquet_path(data_dir, "apm_rig_view").is_file():
        return None
    # Some releases publish 47935.0 in applications and 47935 in the registry.
    # Reject fractional IDs and preserve the exact source string in the lookup.
    ids = {str(row["rig_id"]) for row in rows if row.get("source_family") == "APM"
           and re.fullmatch(r"[0-9]+(?:[.]0+)?", str(row.get("rig_id")))}
    if not ids:
        return {}
    found = duckdb_df(f"""
        SELECT selected.id AS application_rig_id, rig.RIG_ID_NUM AS register_id,
               rig.RIG_NAME AS rig_name, rig.RIG_TYPE_CODE AS rig_type_code,
               try_cast(rig.ABS_CERT_EXPR_DT AS TIMESTAMP) AS abs_certificate_expiration,
               try_cast(rig.CG_CERT_EXPR_DT AS TIMESTAMP) AS coast_guard_certificate_expiration
        FROM (SELECT unnest(?::VARCHAR[]) AS id) selected
        JOIN {parquet_sql(data_dir, "apm_rig_view")} rig
          ON regexp_replace(selected.id, '[.]0+$', '') = rig.RIG_ID_NUM::VARCHAR
        QUALIFY count(*) OVER (PARTITION BY selected.id) = 1
        ORDER BY selected.id
    """, [sorted(ids)])
    return {row.pop("application_rig_id"): row for row in _records(found)}


def well_applications_page(
    data_dir: Path,
    api_well_number: str,
    *,
    page: int = 1,
    page_size: int = 50,
    source: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    data = well_applications(data_dir, api_well_number, 100_000)
    rows = list(data.get("sample", []))
    if source:
        source_key = source.casefold()
        rows = [
            row for row in rows
            if str(row.get("source_family") or "").casefold() == source_key
        ]
    if status:
        status_key = status.casefold()
        rows = [
            row for row in rows
            if status_key in str(row.get("status_code") or "").casefold()
            or status_key in str(row.get("application_type") or "").casefold()
        ]
    result = _paged(rows, page, page_size)
    result["warnings"] = data.get("warnings", [])
    result["rig_register"] = _rig_register(data_dir, result["rows"])
    if any(key != str(row["register_id"]) for key, row in (result["rig_register"] or {}).items()):
        result["warnings"].append(
            "Rig register matches use integer-equivalent IDs. Certificate dates belong to the register, "
            "not necessarily the filing date."
        )
    return result


def well_documents_page(
    data_dir: Path,
    api_well_number: str,
    *,
    page: int = 1,
    page_size: int = 50,
    source: str | None = None,
    query: str | None = None,
    availability: str | None = None,
) -> dict[str, Any]:
    data = well_documents(data_dir, api_well_number, 100_000)
    rows = list(data.get("sample", []))
    if source:
        source_key = source.casefold()
        rows = [
            row for row in rows
            if str(row.get("source_family") or "").casefold() == source_key
        ]
    if query:
        query_key = query.casefold()
        rows = [
            row for row in rows
            if query_key in " ".join(
                str(row.get(field) or "")
                for field in ("document_name", "business_category", "document_id")
            ).casefold()
        ]
    if availability:
        availability_key = availability.casefold()
        rows = [
            row for row in rows
            if str(row.get("availability") or "").casefold() == availability_key
        ]
    result = _paged(rows, page, page_size)
    result["warnings"] = data.get("warnings", [])
    return result


def well_timeline_page(
    data_dir: Path,
    api_well_number: str,
    *,
    page: int = 1,
    page_size: int = 50,
    source: str | None = None,
    category: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    has_documents: bool | None = None,
) -> dict[str, Any]:
    data = well_timeline(data_dir, api_well_number, None, 100_000)
    rows = list(data.get("sample", []))
    if source:
        source_key = source.casefold()
        rows = [
            row for row in rows
            if str(row.get("source_family") or "").casefold() == source_key
        ]
    if category:
        category_key = category.casefold()
        rows = [
            row for row in rows
            if str(row.get("event_category") or "").casefold() == category_key
        ]
    if date_from:
        from_date = pd.to_datetime(date_from, errors="raise").date()
        rows = [
            row for row in rows
            if pd.to_datetime(row.get("event_date"), errors="coerce").date()
            >= from_date
        ]
    if date_to:
        to_date = pd.to_datetime(date_to, errors="raise").date()
        rows = [
            row for row in rows
            if pd.to_datetime(row.get("event_date"), errors="coerce").date()
            <= to_date
        ]
    if has_documents is True:
        rows = [row for row in rows if int(row.get("document_count") or 0) > 0]
    elif has_documents is False:
        rows = [row for row in rows if int(row.get("document_count") or 0) == 0]
    result = _paged(rows, page, page_size)
    result["source_counts"] = data.get("source_counts", {})
    result["warnings"] = data.get("warnings", [])
    return result


def well_timeline_event(
    data_dir: Path,
    api_well_number: str,
    event_id: str,
) -> dict[str, Any]:
    data = well_timeline(data_dir, api_well_number, None, 100_000)
    for row in data.get("sample", []):
        if str(row.get("event_id")) == event_id:
            return _well_timeline_event_detail(
                data_dir,
                api_well_number,
                row,
                data.get("warnings", []),
            )
    return {"event": None, "warnings": data.get("warnings", [])}


def _timeline_detail_section(
    data_dir: Path,
    *,
    key: str,
    title: str,
    dataset_keys: tuple[str, ...],
    sql: str,
    parameters: list[Any],
    warnings: list[str],
) -> dict[str, Any] | None:
    missing = [name for name in dataset_keys if not parquet_path(data_dir, name).is_file()]
    if missing:
        warnings.extend(
            f"Missing optional timeline detail source: {DATASETS[name]}"
            for name in missing
        )
        return None
    frame = duckdb_df(sql, parameters)
    private_columns = [
        column for column in frame.columns if column.casefold() == "local_path"
    ]
    if private_columns:
        frame = frame.drop(columns=private_columns)
    rows = _records(frame)
    return {
        "key": key,
        "title": title,
        "columns": [
            {"key": column, "label": column.replace("_", " ").strip().title()}
            for column in frame.columns
        ],
        "rows": rows,
        "total_count": len(rows),
        "truncated": False,
    }


def _well_timeline_event_detail(
    data_dir: Path,
    api_well_number: str,
    event: dict[str, Any],
    inherited_warnings: list[str],
) -> dict[str, Any]:
    """Return the exact source record and linked records behind one timeline event."""
    source = str(event.get("source_family") or "")
    source_record_id = str(event.get("source_record_id") or "")
    normalized_api = norm_api(api_well_number)
    warnings = list(inherited_warnings)
    sections: list[dict[str, Any]] = []
    narrative = event.get("summary")

    def add_section(
        key: str,
        title: str,
        dataset_keys: tuple[str, ...],
        sql: str,
        parameters: list[Any],
    ) -> dict[str, Any] | None:
        section = _timeline_detail_section(
            data_dir,
            key=key,
            title=title,
            dataset_keys=dataset_keys,
            sql=sql,
            parameters=parameters,
            warnings=warnings,
        )
        if section is not None:
            sections.append(section)
        return section

    if source == "APD":
        add_section(
            "source-record",
            "APD source record",
            ("apd_main",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "apd_main")}
                WHERE regexp_replace(CAST(API_WELL_NUMBER AS VARCHAR), '[^0-9]', '', 'g') = ?
                  AND CAST(SN_APD AS VARCHAR) = ?
                ORDER BY APD_STATUS_DT DESC NULLS LAST
            """,
            [normalized_api, source_record_id],
        )
        add_section(
            "questions",
            "Questions and responses",
            ("apd_questions", "apd_question_responses"),
            f"""
                SELECT
                    question.QUESTION_NUM AS question_number,
                    question.QUESTION AS question,
                    response.QA_RESPONSE_CD AS response_code,
                    response.QA_RESPONSE_TXT AS response
                FROM {parquet_sql(data_dir, "apd_questions")} AS question
                LEFT JOIN {parquet_sql(data_dir, "apd_question_responses")} AS response
                  ON CAST(question.SN_APD_QA AS VARCHAR)
                     = CAST(response.SN_APD_QA AS VARCHAR)
                WHERE CAST(question.SN_APD_FK AS VARCHAR) = ?
                ORDER BY question.QUESTION_NUM
            """,
            [source_record_id],
        )
        add_section(
            "casing",
            "Casing program",
            ("apd_casing_intervals", "apd_casing_sections"),
            f"""
                SELECT interval.*, section.*
                FROM {parquet_sql(data_dir, "apd_casing_intervals")} AS interval
                LEFT JOIN {parquet_sql(data_dir, "apd_casing_sections")} AS section
                  ON interval.SN_APD_CSG_INTV = section.SN_APD_CSNG_INTV_FK
                WHERE CAST(interval.SN_APD_FK AS VARCHAR) = ?
                ORDER BY interval.CSNG_INTV_NUM, section.CASING_SECTION_NUM
            """,
            [source_record_id],
        )
        add_section(
            "geology",
            "Geology",
            ("apd_geologic",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "apd_geologic")}
                WHERE CAST(SN_APD AS VARCHAR) = ?
                ORDER BY TOP_MD NULLS LAST
            """,
            [source_record_id],
        )
        add_section(
            "attachments",
            "Attachments",
            ("application_attachments",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "application_attachments")}
                WHERE parent_type = 'APD' AND CAST(parent_id AS VARCHAR) = ?
                ORDER BY document_date DESC NULLS LAST, document_name
            """,
            [source_record_id],
        )

    elif source == "APM":
        event_section = add_section(
            "source-event",
            "APM source event",
            ("apm_events",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "apm_events")}
                WHERE regexp_replace(CAST(api_well_number AS VARCHAR), '[^0-9]', '', 'g') = ?
                  AND CAST(event_id AS VARCHAR) = ?
                LIMIT 1
            """,
            [normalized_api, str(event.get("event_id"))],
        )
        application_id = None
        if event_section and event_section["rows"]:
            application_id = event_section["rows"][0].get("application_id")
        if application_id is None:
            parts = str(event.get("event_id") or "").split(":", 2)
            application_id = parts[1] if len(parts) > 1 else source_record_id
        application_id = str(application_id)

        add_section(
            "application",
            "APM application",
            ("apm_applications",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "apm_applications")}
                WHERE regexp_replace(CAST(api_well_number AS VARCHAR), '[^0-9]', '', 'g') = ?
                  AND CAST(application_id AS VARCHAR) = ?
            """,
            [normalized_api, application_id],
        )
        narrative_section = add_section(
            "narrative",
            "Procedural narrative",
            ("apm_main_prop_narrative",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "apm_main_prop_narrative")}
                WHERE CAST(SN_APM AS VARCHAR) = ?
            """,
            [application_id],
        )
        if narrative_section and narrative_section["rows"]:
            narrative = (
                narrative_section["rows"][0].get("PROCEDURAL_NARRATIVE")
                or narrative
            )
        add_section(
            "questions",
            "Questions and responses",
            ("apm_questions", "apm_question_responses"),
            f"""
                SELECT
                    question.QUESTION_NUM AS question_number,
                    question.QUESTION AS question,
                    response.RESPONSECODE AS response_code,
                    response.QA_RESPONSE_TXT AS response
                FROM {parquet_sql(data_dir, "apm_questions")} AS question
                LEFT JOIN {parquet_sql(data_dir, "apm_question_responses")} AS response
                  ON CAST(question.SN_APM_QA AS VARCHAR)
                     = CAST(response.SN_APM_QA AS VARCHAR)
                WHERE CAST(question.SN_APM_FK AS VARCHAR) = ?
                ORDER BY question.QUESTION_NUM
            """,
            [application_id],
        )
        for key, title, dataset_key, order_by in (
            ("preventers", "Blowout preventers", "apm_preventers", "SN_APM_PREVENTER"),
            ("suboperations", "Suboperations", "apm_suboperations", "SN_APM_SUBOPERATION"),
            ("resubmittals", "Resubmittals", "apm_resubmittals", "RESUBMITTED_DATE"),
            ("verbals", "Verbal communications", "apm_verbals", "VERBAL_DATE"),
        ):
            add_section(
                key,
                title,
                (dataset_key,),
                f"""
                    SELECT *
                    FROM {parquet_sql(data_dir, dataset_key)}
                    WHERE CAST(SN_APM_FK AS VARCHAR) = ?
                    ORDER BY {order_by}
                """,
                [application_id],
            )
        add_section(
            "attachments",
            "Attachments",
            ("application_attachments",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "application_attachments")}
                WHERE parent_type = 'APM' AND CAST(parent_id AS VARCHAR) = ?
                ORDER BY document_date DESC NULLS LAST, document_name
            """,
            [application_id],
        )

    elif source == "WAR":
        add_section(
            "source-record",
            "Well Activity Report",
            ("war_main",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "war_main")}
                WHERE regexp_replace(CAST(API_WELL_NUMBER AS VARCHAR), '[^0-9]', '', 'g') = ?
                  AND CAST(SN_WAR AS VARCHAR) = ?
            """,
            [normalized_api, source_record_id],
        )
        remarks_section = add_section(
            "activity-remarks",
            "Activity remarks",
            ("war_text",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "war_text")}
                WHERE CAST(SN_WAR AS VARCHAR) = ?
            """,
            [source_record_id],
        )
        if remarks_section and remarks_section["rows"]:
            narrative = remarks_section["rows"][0].get("TEXT_REMARK") or narrative
        for key, title, dataset_key, order_by in (
            ("open-hole", "Open-hole logging", "open_hole_runs", "OPERATIONS_COMPLETED_DATE"),
            ("tubular", "Tubular summary", "war_tubular", "SN_WAR_CSNG_INTV"),
        ):
            add_section(
                key,
                title,
                (dataset_key,),
                f"""
                    SELECT *
                    FROM {parquet_sql(data_dir, dataset_key)}
                    WHERE CAST(SN_WAR_FK AS VARCHAR) = ?
                    ORDER BY {order_by} NULLS LAST
                """,
                [source_record_id],
            )

    elif source == "EOR":
        source_section = add_section(
            "source-record",
            "End-of-operations source record",
            ("eor_main",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "eor_main")}
                WHERE regexp_replace(CAST(API_WELL_NUMBER AS VARCHAR), '[^0-9]', '', 'g') = ?
                  AND CAST(SN_EOR AS VARCHAR) = ?
            """,
            [normalized_api, source_record_id],
        )
        if source_section and source_section["rows"]:
            narrative = (
                source_section["rows"][0].get("OPERATIONAL_NARRATIVE") or narrative
            )
        for key, title, dataset_key in (
            ("completions", "Completions", "eor_completions"),
            ("casing-cuts", "Casing cuts", "eor_cut_casings"),
            ("markers", "Geological markers", "eor_geomarkers"),
        ):
            add_section(
                key,
                title,
                (dataset_key,),
                f"""
                    SELECT *
                    FROM {parquet_sql(data_dir, dataset_key)}
                    WHERE CAST(SN_EOR_FK AS VARCHAR) = ?
                """,
                [source_record_id],
            )
        add_section(
            "perforations",
            "Perforation intervals",
            ("eor_completions", "eor_perf"),
            f"""
                SELECT perforation.*
                FROM {parquet_sql(data_dir, "eor_perf")} AS perforation
                JOIN {parquet_sql(data_dir, "eor_completions")} AS completion
                  ON perforation.SN_EOR_WELL_COMP_FK = completion.SN_EOR_WELL_COMP
                WHERE CAST(completion.SN_EOR_FK AS VARCHAR) = ?
                ORDER BY perforation.PERF_TOP_MD NULLS LAST
            """,
            [source_record_id],
        )

    elif source == "Approval":
        add_section(
            "source-record",
            "Approval source record",
            ("asset_approvals",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "asset_approvals")}
                WHERE CAST(approval_event_id AS VARCHAR) = ?
                  AND LOWER(asset_type) = 'well'
                  AND regexp_replace(CAST(asset_identifier AS VARCHAR), '[^0-9]', '', 'g') = ?
            """,
            [source_record_id, normalized_api],
        )
        add_section(
            "linked-assets",
            "Linked assets",
            ("asset_approvals",),
            f"""
                SELECT *
                FROM {parquet_sql(data_dir, "asset_approvals")}
                WHERE CAST(approval_event_id AS VARCHAR) = ?
                ORDER BY asset_type, asset_identifier
            """,
            [source_record_id],
        )

    else:
        source_queries: dict[str, tuple[str, str, list[Any]]] = {
            "Borehole": (
                "boreholes",
                "regexp_replace(CAST(API_WELL_NUMBER AS VARCHAR), '[^0-9]', '', 'g') = ?",
                [normalized_api],
            ),
            "BHP": (
                "bhp",
                "regexp_replace(CAST(API_WELL_NUMBER AS VARCHAR), '[^0-9]', '', 'g') = ? AND "
                f"{BHP_RECORD_ID_SQL} = ?",
                [normalized_api, source_record_id],
            ),
            "API change": (
                "api_changes",
                "regexp_replace(CAST(API_WELL_NUMBER AS VARCHAR), '[^0-9]', '', 'g') = ? AND CAST(SOURCE_RECORD_ID AS VARCHAR) = ?",
                [normalized_api, source_record_id],
            ),
            "Directional survey": (
                "directional_surveys",
                "regexp_replace(CAST(API_WELL_NUMBER AS VARCHAR), '[^0-9]', '', 'g') = ? AND CAST(SOURCE_RECORD_ID AS VARCHAR) = ?",
                [normalized_api, source_record_id],
            ),
            "Well potential": (
                "well_potential_tests",
                "regexp_replace(CAST(API_WELL_NUMBER AS VARCHAR), '[^0-9]', '', 'g') = ? AND CAST(SOURCE_RECORD_ID AS VARCHAR) = ?",
                [normalized_api, source_record_id],
            ),
            "Completion": (
                "api_well_completions",
                "regexp_replace(CAST(API_WELL_NUMBER AS VARCHAR), '[^0-9]', '', 'g') = ? AND CAST(SOURCE_RECORD_ID AS VARCHAR) = ?",
                [normalized_api, source_record_id],
            ),
        }
        if source == "Decommission":
            stage = source_record_id.split(":")[1] if ":" in source_record_id else ""
            dataset_key = "decom_prop_well" if stage == "proposed" else "decom_spud_well"
            source_queries[source] = (
                dataset_key,
                "regexp_replace(CAST(API_WELL_NUMBER AS VARCHAR), '[^0-9]', '', 'g') = ?",
                [normalized_api],
            )
        query = source_queries.get(source)
        if query:
            dataset_key, condition, parameters = query
            section = add_section(
                "source-record",
                f"{source} source record",
                (dataset_key,),
                f"SELECT * FROM {parquet_sql(data_dir, dataset_key)} WHERE {condition}",
                parameters,
            )
            if source == "BHP" and section is not None:
                section["bhp_units"] = [bhp_source_units(row) for row in section["rows"]]

    return {
        "event": event,
        "narrative": narrative,
        "sections": sections,
        "warnings": list(dict.fromkeys(warnings)),
    }


def well_timeline(
    data_dir: Path,
    api_well_number: str,
    legacy_rows: list[dict[str, Any]] | None,
    sample_limit: int,
) -> dict[str, Any]:
    del legacy_rows
    events: list[dict[str, Any]] = []
    warnings: list[str] = []
    missing_sources: list[str] = []
    exclusions: dict[str, dict[str, int]] = defaultdict(dict)
    today = pd.Timestamp.now().date()

    def add_event(
        *,
        event_id: Any,
        event_date: Any,
        source_family: str,
        event_type: str,
        title: str,
        summary: Any = None,
        event_end_date: Any = None,
        source_record_id: Any = None,
        event_category: str = "operations",
        document_count: Any = 0,
        link_method: str = "exact_api",
        is_planned: bool = False,
    ) -> None:
        parsed = pd.to_datetime(event_date, errors="coerce")
        reason = None
        if pd.isna(parsed):
            reason = "undated or malformed"
        elif parsed.year < 1900:
            reason = "before 1900"
        elif not is_planned and parsed.date() > today:
            reason = "future observed"
        if reason:
            counts = exclusions[source_family]
            counts[reason] = counts.get(reason, 0) + 1
            return
        events.append(
            {
                "event_id": str(event_id),
                "api_well_number": api_well_number,
                "event_date": parsed,
                "event_end_date": event_end_date,
                "event_category": event_category,
                "event_type": event_type,
                "source_family": source_family,
                "source_record_id": (
                    str(source_record_id) if source_record_id is not None else None
                ),
                "title": title,
                "summary": summary,
                "document_count": int(document_count or 0),
                "link_method": link_method,
                "is_planned": bool(is_planned),
            }
        )

    if parquet_path(data_dir, "war_main").is_file():
        war = query_api_dataset(
            data_dir,
            "war_main",
            "API_WELL_NUMBER",
            api_well_number,
            order_by="WAR_START_DT",
        )
        for row in _records(war):
            report_id = row.get("SN_WAR")
            add_event(
                event_id=f"WAR:{report_id}",
                event_date=row.get("WAR_START_DT"),
                event_end_date=row.get("WAR_END_DT"),
                source_family="WAR",
                event_type="war",
                source_record_id=report_id,
                title="Well activity report",
                summary=row.get("RIG_NAME") or row.get("BUS_ASC_NAME"),
                event_category="activity",
                link_method="source_record",
            )
    else:
        missing_sources.append("WAR")

    eor_statuses = set()
    if parquet_path(data_dir, "eor_main").is_file():
        eor = query_api_dataset(
            data_dir,
            "eor_main",
            "API_WELL_NUMBER",
            api_well_number,
            order_by="BOREHOLE_STAT_DT",
        )
        status_labels = {
            "APD": "APPLICATION FOR PERMIT TO DRILL", "AST": "APPROVED SIDETRACK",
            "CNL": "CANCELLED", "COM": "BOREHOLE COMPLETED", "CT": "CORE TEST WELL",
            "DRL": "DRILLING ACTIVE", "DSI": "DRILLING SUSPENDED", "PA": "PERMANENTLY ABANDONED",
            "ST": "BOREHOLE SIDETRACKED", "TA": "TEMPORARILY ABANDONED", "VCW": "VOLUME CHAMBER WELL",
        }
        for row in _records(eor):
            record_id = row.get("SN_EOR")
            status_date = pd.to_datetime(row.get("BOREHOLE_STAT_DT"), errors="coerce")
            code = row.get("BOREHOLE_STAT_CD")
            if pd.notna(status_date) and code is not None:
                code = str(code).strip().upper()
                eor_statuses.add((status_date.date(), status_labels.get(code, code)))
            add_event(
                event_id=f"EOR:{record_id}",
                event_date=status_date,
                source_family="EOR",
                event_type="eor_status",
                source_record_id=record_id,
                title=(
                    f"EOR {row.get('EOR_OPERATION_CD')}"
                    if row.get("EOR_OPERATION_CD")
                    else "End of operations"
                ),
                summary=row.get("OPERATIONAL_NARRATIVE"),
                link_method="source_record",
            )
    else:
        missing_sources.append("EOR")

    if parquet_path(data_dir, "boreholes").is_file():
        borehole = query_api_dataset(
            data_dir,
            "boreholes",
            "API_WELL_NUMBER",
            api_well_number,
        )
        for row in _records(borehole.head(1)):
            add_event(
                event_id=f"BOREHOLE:{api_well_number}:spud",
                event_date=row.get("WELL_SPUD_DATE"),
                source_family="Borehole",
                event_type="well_spud",
                source_record_id=f"{api_well_number}:spud",
                title="Well spudded",
                summary=row.get("WELL_NAME"),
                event_category="milestone",
            )
            add_event(
                event_id=f"BOREHOLE:{api_well_number}:total_depth",
                event_date=row.get("TOTAL_DEPTH_DATE"),
                source_family="Borehole",
                event_type="total_depth",
                source_record_id=f"{api_well_number}:total_depth",
                title="Total depth reached",
                summary=(
                    f"{row.get('BH_TOTAL_MD')} ft MD"
                    if row.get("BH_TOTAL_MD") is not None
                    else None
                ),
                event_category="milestone",
            )
            status_date = pd.to_datetime(row.get("BOREHOLE_STAT_DT"), errors="coerce")
            status = row.get("BOREHOLE_STAT_CD")
            status = str(status).strip().upper() if status is not None else None
            if pd.isna(status_date) or (status_date.date(), status) not in eor_statuses:
                add_event(
                    event_id=f"BOREHOLE:{api_well_number}:status",
                    event_date=status_date,
                    source_family="Borehole",
                    event_type="borehole_status",
                    source_record_id=f"{api_well_number}:status",
                    title="Borehole status",
                    summary=row.get("BOREHOLE_STAT_CD"),
                    event_category="milestone",
                )
    else:
        missing_sources.append("Borehole")

    applications = well_applications(data_dir, api_well_number, 100_000)
    warnings.extend(applications.get("warnings", []))
    for row in applications.get("sample", []):
        if row.get("source_family") != "APD":
            continue
        application_id = row.get("application_id")
        add_event(
            event_id=f"APD:{application_id}:status",
            event_date=row.get("status_date"),
            source_family="APD",
            event_type="apd_status",
            source_record_id=application_id,
            title=(
                f"APD {row.get('application_type')}"
                if row.get("application_type")
                else "APD status"
            ),
            summary=row.get("operator_name"),
            event_category="application",
            document_count=row.get("document_count"),
            link_method="source_record",
        )

    if parquet_path(data_dir, "apm_events").is_file():
        apm = query_api_dataset(
            data_dir,
            "apm_events",
            "api_well_number",
            api_well_number,
            order_by="event_date",
        )
        for row in _records(apm):
            event_type = str(row.get("event_type") or "event")
            add_event(
                event_id=row.get("event_id"),
                event_date=row.get("event_date"),
                event_end_date=row.get("event_end_date"),
                source_family=str(row.get("source_family") or "APM"),
                event_type=event_type,
                source_record_id=row.get("source_record_id"),
                title=str(row.get("title") or "APM event"),
                summary=row.get("summary"),
                event_category=str(row.get("event_category") or "application"),
                document_count=row.get("document_count"),
                link_method=str(row.get("link_method") or "source_parent"),
                is_planned=event_type == "planned_work",
            )
    else:
        missing_sources.append("APM")

    simple_sources = (
        (
            "bhp",
            "BHP",
            "API_WELL_NUMBER",
            "BHTST_DATE",
            "_TIMELINE_SOURCE_RECORD_ID",
            "bhp_survey",
            "Bottom-hole pressure survey",
            "RESERVOIR_NAME",
            "survey",
        ),
        (
            "api_changes",
            "API change",
            "API_WELL_NUMBER",
            "ACTIVITY_DATE",
            "SOURCE_RECORD_ID",
            "api_change",
            "API number changed",
            "PREV_API_NUMBER",
            "administrative",
        ),
        (
            "directional_surveys",
            "Directional survey",
            "API_WELL_NUMBER",
            "RECEIPT_DATE",
            "SOURCE_RECORD_ID",
            "directional_survey_received",
            "Directional survey received",
            "WELL_NAME",
            "survey",
        ),
        (
            "well_potential_tests",
            "Well potential",
            "API_WELL_NUMBER",
            "TEST_DATE",
            "SOURCE_RECORD_ID",
            "well_potential_test",
            "Well potential test",
            "FIELD_NAME",
            "operations",
        ),
    )
    for (
        key,
        source_family,
        api_column,
        date_column,
        id_column,
        event_type,
        title,
        summary_column,
        category,
    ) in simple_sources:
        if not parquet_path(data_dir, key).is_file():
            missing_sources.append(source_family)
            continue
        if key == "bhp":
            frame = duckdb_df(
                f"""
                    SELECT *, {BHP_RECORD_ID_SQL} AS _TIMELINE_SOURCE_RECORD_ID
                    FROM {parquet_sql(data_dir, key)}
                    WHERE regexp_replace(
                        CAST({api_column} AS VARCHAR),
                        '[^0-9]',
                        '',
                        'g'
                    ) = ?
                    ORDER BY {date_column}
                """,
                [norm_api(api_well_number)],
            )
        else:
            frame = query_api_dataset(
                data_dir,
                key,
                api_column,
                api_well_number,
                order_by=date_column,
            )
        for index, row in enumerate(_records(frame), start=1):
            record_id = row.get(id_column) or f"{source_family}:{index}"
            summary = row.get(summary_column)
            if source_family == "API change" and summary is not None:
                summary = f"Previous API {summary}"
            add_event(
                event_id=record_id,
                event_date=row.get(date_column),
                source_family=source_family,
                event_type=event_type,
                source_record_id=record_id,
                title=title,
                summary=summary,
                event_category=category,
                document_count=(
                    1
                    if source_family in {"Directional survey", "Well potential"}
                    else 0
                ),
            )

    if parquet_path(data_dir, "api_well_completions").is_file():
        completions = query_api_dataset(
            data_dir,
            "api_well_completions",
            "API_WELL_NUMBER",
            api_well_number,
            order_by="COMPLETION_DATE",
        )
        for row in _records(completions):
            record_id = row.get("SOURCE_RECORD_ID")
            summary = row.get("PROD_INTERVAL_CD") or row.get("COMP_STATUS_CD")
            add_event(
                event_id=f"{record_id}:completion",
                event_date=row.get("COMPLETION_DATE"),
                source_family="Completion",
                event_type="well_completion",
                source_record_id=record_id,
                title="Well completion",
                summary=summary,
            )
            add_event(
                event_id=f"{record_id}:squeeze",
                event_date=row.get("SQUEEZED_DATE"),
                source_family="Completion",
                event_type="completion_squeeze",
                source_record_id=record_id,
                title="Completion squeezed",
                summary=summary,
            )
    else:
        missing_sources.append("Completion")

    if parquet_path(data_dir, "asset_approvals").is_file():
        approvals = duckdb_df(
            f"""
            SELECT *
            FROM {parquet_sql(data_dir, "asset_approvals")}
            WHERE LOWER(asset_type) = 'well'
              AND link_method = 'exact_attribute'
              AND regexp_replace(
                    CAST(asset_identifier AS VARCHAR),
                    '[^0-9]',
                    '',
                    'g'
                  ) = ?
            ORDER BY event_date
            """,
            [norm_api(api_well_number)],
        )
        for row in _records(approvals):
            add_event(
                event_id=f"APPROVAL:{row.get('approval_event_id')}",
                event_date=row.get("event_date"),
                source_family="Approval",
                event_type="regulatory_approval",
                source_record_id=row.get("approval_event_id"),
                title=str(
                    row.get("approval_type")
                    or row.get("business_process")
                    or "Regulatory approval"
                ),
                summary=row.get("short_description"),
                event_category="approval",
                link_method=str(row.get("link_method") or "exact_attribute"),
            )
    else:
        missing_sources.append("Approval")

    for key, stage in (
        ("decom_prop_well", "proposed"),
        ("decom_spud_well", "installed"),
    ):
        if not parquet_path(data_dir, key).is_file():
            continue
        decom = query_api_dataset(
            data_dir,
            key,
            "API_WELL_NUMBER",
            api_well_number,
            order_by="EFFECTIVE_DATE",
        )
        for row in _records(decom):
            add_event(
                event_id=f"DECOM:{stage}:{api_well_number}",
                event_date=row.get("EFFECTIVE_DATE"),
                event_end_date=row.get("EXPIRATION_DATE"),
                source_family="Decommission",
                event_type="decommission_cost_estimate",
                source_record_id=f"DECOM:{stage}:{api_well_number}",
                title="Decommissioning cost estimate effective",
                summary=row.get("WELL_NAME"),
                event_category="cost",
            )

    events.sort(key=lambda row: row["event_id"])
    events.sort(key=lambda row: str(row.get("event_date") or ""), reverse=True)
    counts: dict[str, int] = defaultdict(int)
    for event in events:
        counts[event["source_family"]] += 1
    warnings.extend(
        f"Missing optional timeline source: {source}"
        for source in dict.fromkeys(missing_sources)
    )
    for source, excluded in sorted(exclusions.items()):
        reasons = ", ".join(
            f"{excluded[reason]:,} {reason}"
            for reason in ("undated or malformed", "before 1900", "future observed")
            if reason in excluded
        )
        warnings.append(f"{source}: excluded {reasons} event(s).")
    return {
        "records": len(events),
        "sample": events[:sample_limit] if sample_limit else [],
        "source_counts": dict(sorted(counts.items())),
        "warnings": list(dict.fromkeys(warnings)),
    }


_PLATFORM_OPTIONAL_FILES = {
    "platform_authority_history": "df_platform_authority_history.parquet",
    "platform_incidents": "df_platform_incidents.parquet",
    "platform_incident_counts": "df_platform_incident_counts.parquet",
    "platform_leases": "df_platform_leases.parquet",
    "platform_right_of_ways": "df_platform_right_of_ways.parquet",
    "platform_right_of_use_easements": "df_platform_right_of_use_easements.parquet",
}


def _asset_optional_path(data_dir: Path, key: str, filename: str) -> Path:
    return data_dir / DATASETS.get(key, filename)


def _asset_optional_sql(data_dir: Path, key: str, filename: str) -> str:
    path = _asset_optional_path(data_dir, key, filename)
    escaped = path.as_posix().replace("'", "''")
    return f"read_parquet('{escaped}')"


def _asset_rows(frame: pd.DataFrame, limit: int | None) -> list[dict[str, Any]]:
    rows = _records(frame)
    return rows if limit is None else rows[: max(limit, 0)]


def _asset_sample_metadata(total_count: int, returned_count: int) -> dict[str, Any]:
    return {
        "returned_count": returned_count,
        "total_count": total_count,
        "truncated": returned_count < total_count,
    }


def _asset_text(value: Any) -> str | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    return None if not text or text.casefold() in {"nan", "<na>", "none"} else text


def _asset_integer(value: Any) -> int | None:
    text = _asset_text(value)
    if text is None:
        return None
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def _platform_identity(row: dict[str, Any]) -> tuple[str, str] | None:
    complex_id = _asset_key(row.get("COMPLEX_ID_NUM"))
    structure_number = _asset_key(row.get("STRUCTURE_NUMBER"))
    if not complex_id or not structure_number:
        return None
    return complex_id, structure_number


def _platform_location_key(
    row: dict[str, Any],
    *,
    name_field: str,
) -> tuple[str, str, str] | None:
    area = _asset_text(row.get("AREA_CODE"))
    block = _asset_text(row.get("BLOCK_NUMBER"))
    name = _asset_text(row.get(name_field))
    if not area or not block or not name:
        return None
    return area.upper(), "".join(block.upper().split()), name.upper()


def _platform_full_approval_key(
    row: dict[str, Any],
    *,
    name_field: str,
) -> tuple[str, str, str, str] | None:
    lease = _asset_text(row.get("LEASE_NUMBER"))
    location = _platform_location_key(row, name_field=name_field)
    if not lease or location is None:
        return None
    return lease.upper(), *location


def _sort_asset_history(
    rows: list[dict[str, Any]],
    date_fields: tuple[str, ...],
) -> None:
    rows.sort(
        key=lambda item: next(
            (str(item[field]) for field in date_fields if item.get(field)), ""
        ),
        reverse=True,
    )


def _platform_register_sql(data_dir: Path) -> str:
    columns = dataset_columns(data_dir, "structures")

    def calendar_date(field: str) -> str:
        if field not in columns:
            return "NULL::VARCHAR"
        return f"CAST({_mixed_timestamp_sql(field)}::DATE AS VARCHAR)"

    return (
        f"(SELECT *, {calendar_date('INSTALL_DATE')} AS register_install_date, "
        f"{calendar_date('REMOVAL_DATE')} AS register_removal_date "
        f"FROM {parquet_sql(data_dir, 'structures')})"
    )


def _platform_lifecycle(source: dict[str, Any], register: dict[str, Any]) -> dict[str, Any]:
    install = _asset_text(source.get("INSTALL_DATE")) or register.get("register_install_date")
    removal = _asset_text(source.get("REMOVAL_DATE")) or register.get("register_removal_date")
    return {"install_date": install, "removal_date": removal, "status": "removed" if removal else "active"}


def _platform_search_keys(query: str | None) -> dict[str, int]:
    query = (query or "").strip().casefold()
    pair = re.fullmatch(r"([0-9]{1,9}):([0-9]{1,9})", query)
    if pair:
        return {"complex_id": int(pair[1]), "structure_number": int(pair[2])}
    complex_id = re.fullmatch(r"complex:([0-9]{1,9})", query)
    return {"complex_id": int(complex_id[1])} if complex_id else {}


def _search_platforms_parquet(
    data_dir: Path,
    *,
    query: str | None = None,
    status: str | None = None,
    company: str | None = None,
    lease: str | None = None,
    area: str | None = None,
    block: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    _require(data_dir, "structures")
    conditions = []
    parameters: list[Any] = []
    keys = _platform_search_keys(query)
    for field, value in keys.items():
        column = {"complex_id": "COMPLEX_ID_NUM", "structure_number": "STRUCTURE_NUMBER"}[field]
        conditions.append(f"TRY_CAST({column} AS DOUBLE) = ?")
        parameters.append(value)
    if query and not keys:
        conditions.append(
            "LOWER(CONCAT_WS(' ', STRUCTURE_NAME, STRUCTURE_NUMBER, COMPLEX_ID_NUM, "
            "BUS_ASC_NAME, FIELD_NAME_CODE, LEASE_NUMBER, AREA_CODE, BLOCK_NUMBER)) "
            "LIKE LOWER(?)"
        )
        parameters.append(f"%{query.strip()}%")
    if status:
        normalized = status.strip().casefold()
        if normalized == "active":
            conditions.append("register_removal_date IS NULL")
        elif normalized == "removed":
            conditions.append("register_removal_date IS NOT NULL")
        else:
            raise ValueError("Platform status must be active or removed")
    for column, value in (
        ("BUS_ASC_NAME", company),
        ("LEASE_NUMBER", lease),
        ("AREA_CODE", area),
        ("BLOCK_NUMBER", block),
    ):
        if value:
            comparator = "LIKE LOWER(?)" if column == "BUS_ASC_NAME" else "= LOWER(?)"
            conditions.append(f"LOWER(CAST({column} AS VARCHAR)) {comparator}")
            parameters.append(f"%{value.strip()}%" if column == "BUS_ASC_NAME" else value.strip())
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    source = _platform_register_sql(data_dir)
    frame = duckdb_df(
        f"""
        SELECT
            COMPLEX_ID_NUM AS complex_id,
            STRUCTURE_NUMBER AS structure_number,
            STRUCTURE_NAME AS structure_name,
            STRUC_TYPE_CODE AS structure_type,
            BUS_ASC_NAME AS operator,
            FIELD_NAME_CODE AS field_code,
            LEASE_NUMBER AS lease_number,
            AREA_CODE AS area_code,
            BLOCK_NUMBER AS block_number,
            register_install_date AS install_date,
            register_removal_date AS removal_date,
            CASE WHEN register_removal_date IS NULL THEN 'active' ELSE 'removed' END AS status,
            WATER_DEPTH AS water_depth_ft,
            MAJ_STRUC_FLAG AS major_structure_flag,
            MANNED_24_HR_FL AS manned_24_hour_flag,
            COUNT(*) OVER() AS _total_count
        FROM {source}
        {where}
        ORDER BY status, operator, structure_name, complex_id, structure_number
        LIMIT ? OFFSET ?
        """,
        [*parameters, page_size, (page - 1) * page_size],
    )
    total = int(frame.iloc[0]["_total_count"]) if not frame.empty else 0
    if frame.empty and page > 1:
        total = int(duckdb_df(f"SELECT count(*) FROM {source} {where}", parameters).iat[0, 0])
    if "_total_count" in frame:
        frame = frame.drop(columns=["_total_count"])
    return {
        "rows": _records(frame),
        "page": page,
        "page_size": page_size,
        "total_count": total,
        "warnings": [],
    }


def search_platforms(
    data_dir: Path,
    *,
    query: str | None = None,
    status: str | None = None,
    company: str | None = None,
    lease: str | None = None,
    area: str | None = None,
    block: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    if status and status.strip().casefold() not in {"active", "removed"}:
        raise ValueError("Platform status must be active or removed")

    source_rows, warnings = _gdb_property_rows(
        data_dir, "Platforms", "Platforms"
    )
    if source_rows is None:
        result = _search_platforms_parquet(
            data_dir,
            query=query,
            status=status,
            company=company,
            lease=lease,
            area=area,
            block=block,
            page=page,
            page_size=page_size,
        )
        result["warnings"] = warnings
        return result

    enrichment: dict[tuple[str, str], dict[str, Any]] = {}
    if parquet_path(data_dir, "structures").is_file():
        frame = duckdb_df(
            f"""
            SELECT
                COMPLEX_ID_NUM,
                STRUCTURE_NUMBER,
                STRUCTURE_NAME,
                STRUC_TYPE_CODE,
                BUS_ASC_NAME,
                FIELD_NAME_CODE,
                LEASE_NUMBER,
                AREA_CODE,
                BLOCK_NUMBER,
                register_install_date,
                register_removal_date,
                WATER_DEPTH,
                MAJ_STRUC_FLAG,
                MANNED_24_HR_FL
            FROM {_platform_register_sql(data_dir)}
            """
        )
        for row in _records(frame):
            if (key := _platform_identity(row)) is not None:
                enrichment.setdefault(key, row)
    else:
        warnings.append(
            "Missing optional platform enrichment: structures Parquet; coverage is partial."
        )

    normalized_rows = []
    for source in source_rows:
        key = _platform_identity(source)
        extra = enrichment.get(key, {}) if key is not None else {}
        normalized_rows.append(
            {
                "complex_id": source.get("COMPLEX_ID_NUM"),
                "structure_number": source.get("STRUCTURE_NUMBER"),
                "structure_name": source.get("STRUCTURE_NAME")
                or extra.get("STRUCTURE_NAME"),
                "structure_type": extra.get("STRUC_TYPE_CODE"),
                "operator": extra.get("BUS_ASC_NAME"),
                "field_code": extra.get("FIELD_NAME_CODE"),
                "lease_number": extra.get("LEASE_NUMBER"),
                "area_code": extra.get("AREA_CODE"),
                "block_number": extra.get("BLOCK_NUMBER"),
                **_platform_lifecycle(source, extra),
                "water_depth_ft": extra.get("WATER_DEPTH"),
                "major_structure_flag": extra.get("MAJ_STRUC_FLAG"),
                "manned_24_hour_flag": extra.get("MANNED_24_HR_FL"),
            }
        )

    def contains(value: Any, expected: str | None) -> bool:
        return not expected or expected.strip().casefold() in str(value or "").casefold()

    def equals(value: Any, expected: str | None) -> bool:
        return not expected or str(value or "").strip().casefold() == expected.strip().casefold()

    filtered = []
    keys = _platform_search_keys(query)
    for row in normalized_rows:
        if any(_asset_key(row[key]) != str(value) for key, value in keys.items()):
            continue
        if query and not keys:
            searchable = " ".join(str(value or "") for value in row.values())
            if query.strip().casefold() not in searchable.casefold():
                continue
        if status and row["status"] != status.strip().casefold():
            continue
        if not contains(row.get("operator"), company):
            continue
        if not equals(row.get("lease_number"), lease):
            continue
        if not equals(row.get("area_code"), area):
            continue
        if not equals(row.get("block_number"), block):
            continue
        filtered.append(row)

    offset = (page - 1) * page_size
    return {
        "rows": filtered[offset : offset + page_size],
        "page": page,
        "page_size": page_size,
        "total_count": len(filtered),
        "warnings": warnings,
    }


def platform_detail(
    data_dir: Path,
    complex_id: int,
    structure_number: int,
    sample_limit: int | None,
) -> dict[str, Any]:
    _require(data_dir, "structures")
    structure = duckdb_df(
        f"""
        SELECT *
        FROM {_platform_register_sql(data_dir)}
        WHERE TRY_CAST(COMPLEX_ID_NUM AS BIGINT) = ?
          AND TRY_CAST(STRUCTURE_NUMBER AS BIGINT) = ?
        LIMIT 1
        """,
        [complex_id, structure_number],
    )
    if structure.empty:
        return {
            "platform": None,
            "lifecycle": None,
            "source_attributes": None,
            "approvals": [],
            "approval_history": [],
            "approval_match_methods": [],
            "regulatory_approvals": [],
            "removal_history": [],
            "authority_history": [],
            "incident_history": [],
            "incident_count": 0,
            "reported_incident_count": None,
            "warnings": [],
        }
    row = _records(structure)[0]
    source_rows, warnings = _gdb_property_rows(
        data_dir, "Platforms", "Platforms"
    )
    source_attributes = None
    lifecycle = _platform_lifecycle({}, row)
    if source_rows is not None:
        wanted = (_asset_key(complex_id), _asset_key(structure_number))
        for source in source_rows:
            if _platform_identity(source) == wanted:
                lifecycle = _platform_lifecycle(source, row)
                source_attributes = {
                    "complex_id": source.get("COMPLEX_ID_NUM"),
                    "structure_number": source.get("STRUCTURE_NUMBER"),
                    "structure_name": source.get("STRUCTURE_NAME"),
                    "install_date": source.get("INSTALL_DATE"),
                    "removal_date": source.get("REMOVAL_DATE"),
                }
                break
    del row["register_install_date"], row["register_removal_date"]

    all_structures = _records(
        duckdb_df(
            f"""
            SELECT COMPLEX_ID_NUM, STRUCTURE_NUMBER, LEASE_NUMBER,
                   AREA_CODE, BLOCK_NUMBER, STRUCTURE_NAME
            FROM {parquet_sql(data_dir, "structures")}
            """
        )
    )
    eligible_keys = (
        {
            key
            for source in source_rows or []
            if (key := _platform_identity(source)) is not None
        }
        if source_rows is not None
        else {
            key
            for item in all_structures
            if (key := _platform_identity(item)) is not None
        }
    )
    full_candidates: defaultdict[tuple[str, str, str, str], set[tuple[str, str]]] = (
        defaultdict(set)
    )
    location_candidates: defaultdict[tuple[str, str, str], set[tuple[str, str]]] = (
        defaultdict(set)
    )
    for item in all_structures:
        key = _platform_identity(item)
        if key is None or key not in eligible_keys:
            continue
        full_key = _platform_full_approval_key(item, name_field="STRUCTURE_NAME")
        location_key = _platform_location_key(item, name_field="STRUCTURE_NAME")
        if full_key:
            full_candidates[full_key].add(key)
        if location_key:
            location_candidates[location_key].add(key)

    wanted = (_asset_key(complex_id), _asset_key(structure_number))
    wanted_location = _platform_location_key(row, name_field="STRUCTURE_NAME")
    approval_rows: list[dict[str, Any]] = []
    ambiguous_approval_count = 0
    approvals_path = parquet_path(data_dir, "platform_approvals")
    if approvals_path.is_file():
        candidate_approvals = _records(
            duckdb_df(f"SELECT * FROM {parquet_sql(data_dir, 'platform_approvals')}")
        )
        for approval in candidate_approvals:
            full_key = _platform_full_approval_key(
                approval, name_field="PLATFORM_NAME"
            )
            location_key = _platform_location_key(
                approval, name_field="PLATFORM_NAME"
            )
            matched_key: tuple[str, str] | None = None
            match_method: str | None = None
            if full_key and len(full_candidates.get(full_key, set())) == 1:
                matched_key = next(iter(full_candidates[full_key]))
                match_method = "lease_location_exact"
            elif location_key and len(location_candidates.get(location_key, set())) == 1:
                matched_key = next(iter(location_candidates[location_key]))
                match_method = "unique_location_fallback"
            if matched_key == wanted and match_method:
                approval["match_method"] = match_method
                approval_rows.append(approval)
            elif location_key == wanted_location and matched_key is None:
                ambiguous_approval_count += 1
        _sort_asset_history(
            approval_rows,
            ("PLATFORM_APPROVAL_DATE", "APPLICATION_RECEIVED_DATE"),
        )
    else:
        warnings.append(f"Missing optional dataset: {approvals_path.name}")

    removals = pd.DataFrame()
    if parquet_path(data_dir, "platform_removals").is_file():
        removals = duckdb_df(
            f"""
            SELECT *
            FROM {parquet_sql(data_dir, "platform_removals")}
            WHERE TRY_CAST(COMPLEX_ID_NUM AS BIGINT) = ?
              AND TRY_CAST(STRUCTURE_NUMBER AS BIGINT) = ?
            ORDER BY REMOVAL_DATE DESC NULLS LAST, APPLICATION_FINAL_ACTION_DATE DESC NULLS LAST
            """,
            [complex_id, structure_number],
        )
    else:
        warnings.append(
            f"Missing optional dataset: {DATASETS['platform_removals']}"
        )
    regulatory_approvals = pd.DataFrame()
    if parquet_path(data_dir, "asset_approvals").is_file():
        regulatory_approvals = duckdb_df(
            f"""
            SELECT *
            FROM {parquet_sql(data_dir, "asset_approvals")}
            WHERE LOWER(asset_type) = 'platform'
              AND link_method = 'exact_attribute'
              AND LOWER(CAST(asset_identifier AS VARCHAR)) = LOWER(?)
            ORDER BY event_date DESC NULLS LAST, approval_event_id
            """,
            [f"complex:{complex_id}"],
        )
    else:
        warnings.append(f"Missing optional dataset: {DATASETS['asset_approvals']}")

    lease_statuses: dict[str, str | None] = {}
    right_of_ways: dict[str, dict[str, Any]] = {}
    right_of_use_easements: dict[str, dict[str, Any]] = {}
    lookup_targets = (
        ("platform_leases", lease_statuses, "LEASE_NUMBER"),
        ("platform_right_of_ways", right_of_ways, "SN_ROW"),
        (
            "platform_right_of_use_easements",
            right_of_use_easements,
            "SN_RUE",
        ),
    )
    for key, target, key_column in lookup_targets:
        filename = _PLATFORM_OPTIONAL_FILES[key]
        path = _asset_optional_path(data_dir, key, filename)
        if not path.is_file():
            warnings.append(f"Missing optional dataset: {filename}")
            continue
        for item in _records(
            duckdb_df(f"SELECT * FROM {_asset_optional_sql(data_dir, key, filename)}")
        ):
            normalized_key = _asset_text(item.get(key_column))
            if not normalized_key:
                continue
            if key == "platform_leases":
                target[normalized_key.upper()] = _asset_text(
                    item.get("LEASE_STATUS_CD")
                )
            else:
                target[normalized_key.upper()] = item

    authority_history: list[dict[str, Any]] = []
    authority_filename = _PLATFORM_OPTIONAL_FILES["platform_authority_history"]
    authority_path = _asset_optional_path(
        data_dir, "platform_authority_history", authority_filename
    )
    if authority_path.is_file():
        authority_source = _records(
            duckdb_df(
                f"""
                SELECT *
                FROM {_asset_optional_sql(data_dir, 'platform_authority_history', authority_filename)}
                WHERE TRY_CAST(COMPLEX_ID_NUM AS BIGINT) = ?
                  AND TRY_CAST(STRUCTURE_NUMBER AS BIGINT) = ?
                """,
                [complex_id, structure_number],
            )
        )
        for item in authority_source:
            surface_lease = _asset_text(item.get("SURF_LEASE_NUM"))
            state_lease = _asset_text(item.get("STATE_LEASE_NUM"))
            row_key = _asset_text(item.get("SN_ROW_FK"))
            rue_key = _asset_text(item.get("SN_RUE_FK"))
            row_record = right_of_ways.get(row_key.upper()) if row_key else None
            rue_record = (
                right_of_use_easements.get(rue_key.upper()) if rue_key else None
            )
            if surface_lease:
                kind = "federal_lease"
                number = surface_lease
                status_code = lease_statuses.get(surface_lease.upper())
                holder = None
            elif row_record:
                kind = "right_of_way"
                number = _asset_text(row_record.get("ROW_NUMBER"))
                status_code = _asset_text(row_record.get("ROW_STATUS_CD"))
                holder = _asset_text(row_record.get("BUS_ASC_NAME"))
            elif rue_record:
                kind = "right_of_use_and_easement"
                number = _asset_text(rue_record.get("RUE_NUMBER"))
                status_code = _asset_text(rue_record.get("TEMP"))
                holder = _asset_text(rue_record.get("BUS_ASC_NAME"))
            elif state_lease:
                kind = "state_lease"
                number = state_lease
                status_code = None
                holder = None
            else:
                kind = "other"
                number = None
                status_code = None
                holder = None
            authority_history.append(
                {
                    "authority_type_code": _asset_text(
                        item.get("PLTFRM_ATH_TYPE")
                    ),
                    "authority_kind": kind,
                    "authority_number": number,
                    "status_code": status_code,
                    "holder": holder,
                    "surface_lease_number": surface_lease,
                    "state_lease_number": state_lease,
                }
            )
    else:
        warnings.append(f"Missing optional dataset: {authority_filename}")

    incident_history: list[dict[str, Any]] = []
    incidents_filename = _PLATFORM_OPTIONAL_FILES["platform_incidents"]
    incidents_path = _asset_optional_path(
        data_dir, "platform_incidents", incidents_filename
    )
    if incidents_path.is_file():
        incident_source = _records(
            duckdb_df(
                f"""
                SELECT *
                FROM {_asset_optional_sql(data_dir, 'platform_incidents', incidents_filename)}
                WHERE TRY_CAST(ID_NUMBER AS BIGINT) = ?
                  AND TRY_CAST(STRUCTURE_NUMBER AS BIGINT) = ?
                """,
                [complex_id, structure_number],
            )
        )
        incident_fields = {
            "incident_number": "INC_NUMBER",
            "enforcement_code": "INC_ENFRC_CODE",
            "structure_name": "STRUCTURE_NAME",
            "company_number": "MMS_COMPANY_NUM",
            "company_name": "COMPANY_NAME",
            "issue_date": "INC_ISSUE_DATE",
            "inspection_date": "INSP_DATE",
        }
        incident_history = [
            {
                output: item.get(source)
                for output, source in incident_fields.items()
            }
            for item in incident_source
        ]
        _sort_asset_history(incident_history, ("issue_date", "inspection_date"))
    else:
        warnings.append(f"Missing optional dataset: {incidents_filename}")

    reported_incident_count = None
    counts_filename = _PLATFORM_OPTIONAL_FILES["platform_incident_counts"]
    counts_path = _asset_optional_path(
        data_dir, "platform_incident_counts", counts_filename
    )
    if counts_path.is_file():
        count_rows = _records(
            duckdb_df(
                f"""
                SELECT INC_COUNT
                FROM {_asset_optional_sql(data_dir, 'platform_incident_counts', counts_filename)}
                WHERE TRY_CAST(ID_NUMBER AS BIGINT) = ?
                  AND TRY_CAST(STRUCTURE_NUMBER AS BIGINT) = ?
                """,
                [complex_id, structure_number],
            )
        )
        for item in count_rows:
            value = _asset_integer(item.get("INC_COUNT"))
            if value is not None:
                reported_incident_count = value
    else:
        warnings.append(f"Missing optional dataset: {counts_filename}")

    row.pop("LATITUDE", None)
    row.pop("LONGITUDE", None)
    row.pop("PTFRM_X_LOCATION", None)
    row.pop("PTFRM_Y_LOCATION", None)
    if ambiguous_approval_count:
        warnings.append(
            f"Excluded {ambiguous_approval_count} platform approval record(s) because "
            "their lease/location or location-only key matched multiple structures."
        )
    if not regulatory_approvals.empty and not approval_rows:
        warnings.append(
            f"Regulatory approvals resolve to complex {complex_id}, not specifically "
            f"to structure {structure_number}; they are returned as complex-level links."
        )
    returned_approvals = (
        approval_rows
        if sample_limit is None
        else approval_rows[: max(sample_limit, 0)]
    )
    returned_regulatory = _asset_rows(regulatory_approvals, sample_limit)
    returned_removals = _asset_rows(removals, sample_limit)
    returned_authorities = (
        authority_history
        if sample_limit is None
        else authority_history[: max(sample_limit, 0)]
    )
    returned_incidents = (
        incident_history
        if sample_limit is None
        else incident_history[: max(sample_limit, 0)]
    )
    approval_match_methods = sorted(
        {str(item["match_method"]) for item in approval_rows}
    )
    return {
        "platform": row,
        "lifecycle": lifecycle,
        "source_attributes": source_attributes,
        "approvals": returned_approvals,
        "approval_history": returned_approvals,
        "approval_match_methods": approval_match_methods,
        "approval_matching": {
            "match_basis": "unique lease+area+block+name, then unique area+block+name",
            "matched_count": len(approval_rows),
            "excluded_ambiguous_count": ambiguous_approval_count,
        },
        "regulatory_approvals": returned_regulatory,
        "removal_history": returned_removals,
        "authority_history": returned_authorities,
        "incident_history": returned_incidents,
        "incident_count": len(incident_history) if incidents_path.is_file() else None,
        "returned_incident_row_count": len(returned_incidents),
        "reported_incident_count": reported_incident_count,
        "sampling": {
            "sample_limit": sample_limit,
            "approvals": _asset_sample_metadata(
                len(approval_rows), len(returned_approvals)
            ),
            "regulatory_approvals": _asset_sample_metadata(
                len(regulatory_approvals), len(returned_regulatory)
            ),
            "removal_history": _asset_sample_metadata(
                len(removals), len(returned_removals)
            ),
            "authority_history": _asset_sample_metadata(
                len(authority_history), len(returned_authorities)
            ),
            "incident_history": _asset_sample_metadata(
                len(incident_history), len(returned_incidents)
            ),
        },
        "warnings": list(dict.fromkeys(warnings)),
    }


def _normalized_pipeline_products(
    product: str | list[str] | None,
) -> list[str]:
    items = [product] if isinstance(product, str) else product or []
    return list(
        dict.fromkeys(
            value
            for item in items
            for value in (part.strip() for part in str(item).split(","))
            if value
        )
    )


def _search_pipelines_parquet(
    data_dir: Path,
    *,
    status: str | None = None,
    product: str | list[str] | None = None,
    company: str | None = None,
    query: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    _require(data_dir, "pipeline_permit_segments")
    conditions: list[str] = []
    parameters: list[Any] = []
    if status:
        conditions.append("LOWER(CAST(status_code AS VARCHAR)) = LOWER(?)")
        parameters.append(status.strip())
    products = _normalized_pipeline_products(product)
    if products:
        placeholders = ", ".join("LOWER(?)" for _value in products)
        conditions.append(
            f"LOWER(CAST(product_code AS VARCHAR)) IN ({placeholders})"
        )
        parameters.extend(products)
    if company:
        conditions.append("LOWER(COALESCE(operator_name, '')) LIKE LOWER(?)")
        parameters.append(f"%{company.strip()}%")
    if query:
        conditions.append(
            "LOWER(CONCAT_WS(' ', segment_number, origin_name, destination_name, "
            "operator_name, origin_area_code, origin_block_number, destination_area_code, "
            "destination_block_number)) LIKE LOWER(?)"
        )
        parameters.append(f"%{query.strip()}%")
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    frame = duckdb_df(
        f"""
        WITH ranked AS (
            SELECT *,
                ROW_NUMBER() OVER (
                    PARTITION BY CAST(segment_number AS VARCHAR)
                    ORDER BY approved_date DESC NULLS LAST, source_row_number
                ) AS version_rank
            FROM {parquet_sql(data_dir, "pipeline_permit_segments")}
            {where}
        )
        SELECT
            segment_number,
            origin_name,
            origin_area_code,
            origin_block_number,
            origin_lease_number,
            destination_name,
            destination_area_code,
            destination_block_number,
            destination_lease_number,
            approved_date,
            status_code,
            product_code,
            operator_number,
            operator_name,
            max_water_depth_ft,
            maop_psi,
            segment_length_ft,
            authority_code,
            abandonment_date,
            out_of_service_date,
            COUNT(*) OVER() AS _total_count
        FROM ranked
        WHERE version_rank = 1
        ORDER BY segment_number
        LIMIT ? OFFSET ?
        """,
        [*parameters, page_size, (page - 1) * page_size],
    )
    total = int(frame.iloc[0]["_total_count"]) if not frame.empty else 0
    if "_total_count" in frame:
        frame = frame.drop(columns=["_total_count"])
    return {
        "rows": _records(frame),
        "page": page,
        "page_size": page_size,
        "total_count": total,
        "warnings": [],
    }


def _pipeline_attributes(row):
    return {
        "segment_number": row.get("SEGMENT_NUM"), "segment_length_ft": row.get("SEG_LENGTH"),
        "status_code": row.get("STATUS_CODE"), "size_code": row.get("PPL_SIZE_CODE"),
        "row_number": row.get("ROW_NUMBER"), "product_code": row.get("PROD_CODE"),
        "approval_code": row.get("APRV_CODE"), "company": row.get("SDE_COMPANY_DESG"),
    }


def _published_segments(data_dir, warnings, segment=None):
    """Look up verified attributes. The Parquet index sorts segment IDs as text."""
    if not (data_dir / "app_ready" / "current.json").is_file():
        return None
    from well_research_sources import Sources
    sources = Sources(data_dir)
    try:
        path = sources.artifact("pipelines/segments.parquet")
        condition = " WHERE id = ?" if segment is not None else ""
        params = [str(path), segment] if segment is not None else [str(path)]
        rows = [json.loads(r["payload"]) for r in sources._rows(
            "SELECT payload FROM read_parquet(?)" + condition + " ORDER BY id", params)]
    except (ResearchDataError, duckdb.Error, KeyError, ValueError) as error:
        warnings.append(f"Pipeline inventory unavailable, trying local attributes. {error}")
        return None
    if segment is not None:
        return rows

    # Read only the ordered IDs, so paging agrees with the desktop across filters.
    try:
        index = sources.artifact("pipelines/map.section.json.gz")
        ordered = sources._rows("""
            SELECT feature.properties.segment_number AS id
            FROM (SELECT unnest(data.geojson.features) AS feature
                  FROM read_json(?, maximum_object_size=67108864,
                       columns={data:'STRUCT(geojson STRUCT(features STRUCT(properties STRUCT(segment_number BIGINT))[]))'}))
        """, [str(index)])
        ranks = {row["id"]: index for index, row in enumerate(ordered)}
        if len(ranks) != len(rows) or any(row["segment_number"] not in ranks for row in rows):
            raise ValueError("segment inventories differ")
        rows.sort(key=lambda row: ranks[row["segment_number"]])
    except (ResearchDataError, duckdb.Error, ValueError, KeyError) as error:
        warnings.append(f"Desktop pipeline ordering unavailable. Using inventory ID order. {error}")
    return rows


def search_pipelines(
    data_dir: Path,
    *,
    status: str | None = None,
    product: str | list[str] | None = None,
    company: str | None = None,
    query: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    # The verified publication includes exactly the GIS segments used by the desktop.
    inventory = "pipelines/segments.parquet"
    warnings = []
    normalized_rows = _published_segments(data_dir, warnings)
    if normalized_rows is None:
        inventory = "Pipelines.gdb"
        source_rows, messages = _gdb_property_rows(
            data_dir, "Pipelines", "Pipelines"
        )
        warnings.extend(messages)
        if source_rows is None:
            result = _search_pipelines_parquet(
                data_dir,
                status=status,
                product=product,
                company=company,
                query=query,
                page=page,
                page_size=page_size,
            )
            result["warnings"] = warnings
            return result

        normalized_rows = [_pipeline_attributes(row) for row in source_rows]

    def equals(value: Any, expected: str | None) -> bool:
        return not expected or str(value or "").strip().casefold() == expected.strip().casefold()

    products = {
        value.casefold() for value in _normalized_pipeline_products(product)
    }
    filtered = []
    for row in normalized_rows:
        if not equals(row.get("status_code"), status):
            continue
        if products and str(row.get("product_code") or "").strip().casefold() not in products:
            continue
        if company and company.strip().casefold() not in str(row.get("company") or "").casefold():
            continue
        searchable = " ".join(str(value or "") for value in row.values())
        if query and query.strip().casefold() not in searchable.casefold():
            continue
        filtered.append(row)

    def length(rows):
        return sum(int(row.get("segment_length_ft") or 0) for row in rows)

    matched_ft, total_ft = length(filtered), length(normalized_rows)
    offset = (page - 1) * page_size
    return {
        "rows": filtered[offset : offset + page_size],
        "page": page,
        "page_size": page_size,
        "summary": {
            "source": inventory, "matched_segments": len(filtered), "total_segments": len(normalized_rows),
            "matched_length_ft": matched_ft, "total_length_ft": total_ft,
            "matched_miles": round(matched_ft / 5280, 1), "total_miles": round(total_ft / 5280, 1),
        },
        "total_count": len(filtered),
        "warnings": warnings,
    }


def _installation_burial(
    data_dir: Path, segment_number: str, warnings: list[str]
) -> dict[str, Any]:
    key = "pipeline_masters"
    source = DATASETS[key]
    result = {
        "source": source,
        "field": "BUR_DSGN_FL",
        "scope": "Installation design flag. Burial depth and current cover are not provided.",
        "status": "source_unavailable",
        "raw_code": None,
        "meaning": None,
    }
    if not parquet_path(data_dir, key).is_file():
        warnings.append(f"Missing optional dataset: {source}; coverage is partial.")
        return result
    try:
        matches = duckdb_df(
            f"""SELECT BUR_DSGN_FL FROM {parquet_sql(data_dir, key)}
                WHERE CAST(SEGMENT_NUM AS VARCHAR) = ?""",
            [segment_number],
        )
    except (duckdb.Error, OSError) as error:
        warnings.append(f"Cannot read installation burial from {source}: {error}")
        return result
    if matches.empty:
        result["status"] = "no_matching_segment"
        return result
    if len(matches) > 1:
        warnings.append(f"Multiple Pipeline Masters records match segment {segment_number}.")
        result["status"] = "ambiguous_segment"
        return result
    raw_code = to_jsonable(matches.iloc[0]["BUR_DSGN_FL"])
    code = str(raw_code or "").strip().upper()
    meanings = {"Y": "Buried", "N": "Not buried", "S": "Self-burial", "W": "Waiver"}
    result["raw_code"] = raw_code
    if code in meanings:
        result.update(status="reported", meaning=meanings[code])
    elif code:
        result.update(status="unknown_code", meaning="Unknown code")
    else:
        result.update(status="not_reported", meaning="Not reported")
    return result


def pipeline_detail(
    data_dir: Path,
    segment_number: str,
    *,
    history_page: int = 1,
    history_page_size: int = 50,
    sample_limit: int | None = 10,
) -> dict[str, Any]:
    _require(data_dir, "pipeline_permit_segments")
    warnings = []
    burial = _installation_burial(data_dir, segment_number, warnings)
    published = _published_segments(data_dir, warnings, _asset_key(segment_number))
    source_attributes = published[0] if published else None
    if published is None:
        source_rows, messages = _gdb_property_rows(data_dir, "Pipelines", "Pipelines")
        warnings.extend(messages)
        for source in source_rows or []:
            if _asset_key(source.get("SEGMENT_NUM")) == _asset_key(segment_number):
                source_attributes = _pipeline_attributes(source)
                if burial["status"] != "source_unavailable":
                    source_attributes["burial_code"] = burial["raw_code"]
                break
    permits = duckdb_df(
        f"""
        SELECT *
        FROM {parquet_sql(data_dir, "pipeline_permit_segments")}
        WHERE CAST(segment_number AS VARCHAR) = ?
        ORDER BY approved_date DESC NULLS LAST, source_row_number
        """,
        [segment_number],
    )
    if permits.empty:
        return {
            "segment": None,
            "installation_burial": burial,
            "source_attributes": source_attributes,
            "permit_history": {"rows": [], "total_count": 0},
            "submittals": [],
            "submittal_history": {
                "rows": [],
                "page": history_page,
                "page_size": history_page_size,
                "total_count": 0,
            },
            "connections": [],
            "platform_matches": [],
            "approvals": [],
            "flow_context": None,
            "flow_coverage": None,
            "warnings": warnings,
        }
    permit_rows = _records(permits)
    latest = dict(permit_rows[0])
    origin_key = latest.get("origin_endpoint_key")
    destination_key = latest.get("destination_endpoint_key")
    connection_conditions = []
    connection_parameters: list[Any] = [segment_number]
    for endpoint in (origin_key, destination_key):
        if endpoint:
            connection_conditions.extend(
                ["origin_endpoint_key = ?", "destination_endpoint_key = ?"]
            )
            connection_parameters.extend([endpoint, endpoint])
    connections = pd.DataFrame()
    if connection_conditions:
        connections = duckdb_df(
            f"""
            SELECT DISTINCT
                segment_number,
                origin_name,
                destination_name,
                operator_name,
                status_code,
                product_code
            FROM {parquet_sql(data_dir, "pipeline_permit_segments")}
            WHERE CAST(segment_number AS VARCHAR) <> ?
              AND ({' OR '.join(connection_conditions)})
            ORDER BY segment_number
            """,
            connection_parameters,
        )
    submittals = pd.DataFrame()
    if parquet_path(data_dir, "pipeline_submittals").is_file():
        submittals = duckdb_df(
            f"""
            SELECT *
            FROM {parquet_sql(data_dir, "pipeline_submittals")}
            WHERE CAST(segment_number AS VARCHAR) = ?
            ORDER BY status_date DESC NULLS LAST, received_date DESC NULLS LAST
            """,
            [segment_number],
        )
    else:
        warnings.append(
            f"Missing optional dataset: {DATASETS['pipeline_submittals']}"
        )
    approvals = pd.DataFrame()
    if parquet_path(data_dir, "asset_approvals").is_file():
        approvals = duckdb_df(
            f"""
            SELECT *
            FROM {parquet_sql(data_dir, "asset_approvals")}
            WHERE LOWER(asset_type) = 'pipeline'
              AND link_method = 'exact_attribute'
              AND LOWER(CAST(asset_identifier AS VARCHAR)) = LOWER(?)
            ORDER BY event_date DESC NULLS LAST
            """,
            [segment_number],
        )
    else:
        warnings.append(f"Missing optional dataset: {DATASETS['asset_approvals']}")
    platform_matches = pd.DataFrame()
    if parquet_path(data_dir, "structures").is_file():
        conditions = []
        parameters = []
        for prefix in ("origin", "destination"):
            name = latest.get(f"{prefix}_name")
            area = latest.get(f"{prefix}_area_code")
            block = latest.get(f"{prefix}_block_number")
            if name and area and block:
                conditions.append(
                    "(UPPER(TRIM(STRUCTURE_NAME)) = UPPER(TRIM(?)) "
                    "AND UPPER(TRIM(AREA_CODE)) = UPPER(TRIM(?)) "
                    "AND REGEXP_REPLACE(UPPER(TRIM(BLOCK_NUMBER)), '\\s+', '', 'g') "
                    "= REGEXP_REPLACE(UPPER(TRIM(?)), '\\s+', '', 'g'))"
                )
                parameters.extend([name, area, block])
        if conditions:
            platform_matches = duckdb_df(
                f"""
                SELECT
                    COMPLEX_ID_NUM AS complex_id,
                    STRUCTURE_NUMBER AS structure_number,
                    STRUCTURE_NAME AS structure_name,
                    BUS_ASC_NAME AS operator,
                    AREA_CODE AS area_code,
                    BLOCK_NUMBER AS block_number,
                    LEASE_NUMBER AS lease_number,
                    REMOVAL_DATE AS removal_date
                FROM {parquet_sql(data_dir, "structures")}
                WHERE {' OR '.join(conditions)}
                ORDER BY complex_id, structure_number
                """,
                parameters,
            )
    else:
        warnings.append(f"Missing optional dataset: {DATASETS['structures']}")
    offset = (history_page - 1) * history_page_size
    submittal_rows = _records(submittals)
    submittal_offset = (history_page - 1) * history_page_size
    submittal_page = submittal_rows[
        submittal_offset : submittal_offset + history_page_size
    ]
    source_status = (source_attributes or {}).get("status_code")
    permit_status = latest.get("status_code")
    if (
        source_status
        and permit_status
        and str(source_status).casefold() != str(permit_status).casefold()
    ):
        warnings.append(
            f"Pipeline source status {source_status} differs from latest permit "
            f"status {permit_status}; both are preserved with their source context."
        )
    from well_research_flow import flow_context

    flow, flow_coverage, flow_warnings = flow_context(
        data_dir,
        [
            permit.get(f"{side}_lease_number")
            for permit in permit_rows
            for side in ("origin", "destination")
        ],
    )
    warnings.extend(flow_warnings)
    returned_connections = _asset_rows(connections, sample_limit)
    returned_platform_matches = _asset_rows(platform_matches, sample_limit)
    returned_approvals = _asset_rows(approvals, sample_limit)
    return {
        "segment": latest,
        "installation_burial": burial,
        "source_attributes": source_attributes,
        "permit_history": {
            "rows": permit_rows[offset : offset + history_page_size],
            "page": history_page,
            "page_size": history_page_size,
            "total_count": len(permit_rows),
        },
        "submittals": submittal_page,
        "submittal_history": {
            "rows": submittal_page,
            "page": history_page,
            "page_size": history_page_size,
            "total_count": len(submittal_rows),
        },
        "connections": returned_connections,
        "platform_matches": returned_platform_matches,
        "approvals": returned_approvals,
        "flow_context": flow,
        "flow_coverage": flow_coverage,
        "sampling": {
            "sample_limit": sample_limit,
            "connections": _asset_sample_metadata(
                len(connections), len(returned_connections)
            ),
            "platform_matches": _asset_sample_metadata(
                len(platform_matches), len(returned_platform_matches)
            ),
            "approvals": _asset_sample_metadata(
                len(approvals), len(returned_approvals)
            ),
        },
        "warnings": list(dict.fromkeys(warnings)),
    }


def bulk_files(
    data_dir: Path,
    api_well_numbers: list[str],
    sample_limit: int = 10,
) -> dict[str, Any]:
    values = list(dict.fromkeys(value.strip() for value in api_well_numbers if value.strip()))
    if not values:
        raise ValueError("Provide at least one API well number")
    placeholders = ", ".join("?" for _ in values)
    attachments = duckdb_df(
        f"""
        SELECT
            API_WELL_NUMBER AS api_well_number,
            ATT_NAME AS attachment_name,
            ATT_EXTENSION AS attachment_extension,
            BUS_ASC_NAME AS operator_name,
            Source AS source,
            COUNT(*) AS duplicate_count
        FROM {parquet_sql(data_dir, "attachments")}
        WHERE API_WELL_NUMBER IN ({placeholders})
        GROUP BY ALL
        ORDER BY API_WELL_NUMBER, ATT_NAME, Source
        """,
        values,
    )
    files = duckdb_df(
        f"""
        SELECT
            API AS api_well_number,
            DOC_ID AS document_id,
            DOC_TYPE AS document_type,
            FILE_EXT AS file_extension,
            RUN_DATE AS run_date,
            FILE_SIZE AS file_size_source,
            LOG_SOURCE AS log_source,
            RELEASABLE_DATE AS releasable_date,
            CREATED_DATE AS created_date,
            LEASE AS lease_number,
            AREA AS area,
            BLOCK AS block
        FROM {parquet_sql(data_dir, "frs")}
        WHERE API IN ({placeholders})
        ORDER BY API, CREATED_DATE DESC NULLS LAST, DOC_ID
        """,
        values,
    )
    return {
        "api_well_numbers": values,
        "attachments": _records(attachments.head(sample_limit)),
        "files": _records(files.head(sample_limit)),
        "sample_limit": sample_limit,
        "counts": {
            "raw_attachment_rows": int(attachments["duplicate_count"].fillna(0).sum())
            if not attachments.empty
            else 0,
            "distinct_attachment_rows": int(len(attachments)),
            "frs_file_rows": int(len(files)),
        },
    }


def bulk_war(
    data_dir: Path,
    api_well_numbers: list[str],
    sample_limit: int = 10,
) -> dict[str, Any]:
    values = list(dict.fromkeys(value.strip() for value in api_well_numbers if value.strip()))
    if not values:
        raise ValueError("Provide at least one API well number")
    placeholders = ", ".join("?" for _ in values)
    frame = duckdb_df(
        f"""
        SELECT
            main.API_WELL_NUMBER AS api_well_number,
            main.SN_WAR AS report_id,
            main.WAR_START_DT AS start_date,
            main.WAR_END_DT AS end_date,
            main.RIG_NAME AS rig_name,
            main.BUS_ASC_NAME AS operator_name,
            remarks.TEXT_REMARK AS activity_remark
        FROM {parquet_sql(data_dir, "war_main")} main
        LEFT JOIN {parquet_sql(data_dir, "war_text")} remarks USING (SN_WAR)
        WHERE main.API_WELL_NUMBER IN ({placeholders})
        ORDER BY main.API_WELL_NUMBER, main.WAR_START_DT NULLS LAST, main.SN_WAR
        """,
        values,
    )
    return {
        "api_well_numbers": values,
        "rows": _records(frame.head(sample_limit)),
        "sample_limit": sample_limit,
        "counts": {"war_rows": int(len(frame))},
    }


def raw_well_records(
    data_dir: Path,
    api_well_number: str,
    dataset: str,
    *,
    page: int = 1,
    page_size: int = 25,
    metric: bool = False,
) -> dict[str, Any]:
    if dataset not in RAW_DATASETS:
        raise ValueError(
            f"Unknown raw dataset '{dataset}'. Use one of: {', '.join(sorted(RAW_DATASETS))}"
        )
    key, api_column = RAW_DATASETS[dataset]
    if metric and key != "bhp":
        raise ValueError("--metric requires the bhp_surveys raw dataset")
    if not parquet_path(data_dir, key).is_file():
        warning = f"Missing optional dataset: {DATASETS[key]}"
        result = {
            "dataset": dataset,
            "rows": [],
            "page": page,
            "page_size": page_size,
            "total_count": None,
            "warning": warning,
            "warnings": [warning],
        }
        if key == "bhp":
            result.update(units=BHP_UNITS, bhp_units=[])
            if metric:
                result["bhp_metric"] = []
        return result
    if dataset in {"eor_completions", "hydrocarbon_intervals"}:
        _require(data_dir, "eor_main")
        record_id = "SN_EOR_WELL_COMP" if dataset == "eor_completions" else "SN_HC_BEARING_INTVL"
        projection = (
            f"SELECT child.* FROM {parquet_sql(data_dir, key)} child "
            f"WHERE child.SN_EOR_FK IN (SELECT SN_EOR FROM {parquet_sql(data_dir, 'eor_main')} "
            "WHERE API_WELL_NUMBER = ?)"
        )
        total = int(duckdb_df(f"SELECT COUNT(*) AS n FROM ({projection})", [api_well_number]).iloc[0]["n"])
        frame = duckdb_df(
            f"{projection} ORDER BY child.{record_id} LIMIT ? OFFSET ?",
            [api_well_number, page_size, (page - 1) * page_size],
        )
        return {"dataset": dataset, "rows": _records(frame), "page": page, "page_size": page_size, "total_count": total}
    if api_column:
        target = norm_api(api_well_number)
        source = parquet_sql(data_dir, key)
        where = f"""regexp_replace(CAST("{api_column}" AS VARCHAR), '[^0-9]', '', 'g') = ?"""
        frame = duckdb_df(
            f"""
            SELECT *, COUNT(*) OVER() AS _total_count
            FROM {source}
            WHERE {where}
            LIMIT ? OFFSET ?
            """,
            [target, page_size, (page - 1) * page_size],
        )
        total = int(frame.iloc[0]["_total_count"]) if not frame.empty else 0
        if key == "bhp" and frame.empty and page > 1:
            total = int(duckdb_df(f"SELECT count(*) FROM {source} WHERE {where}", [target]).iat[0, 0])
        if "_total_count" in frame:
            frame = frame.drop(columns=["_total_count"])
        rows = _records(frame)
        result = {
            "dataset": dataset,
            "rows": rows,
            "page": page,
            "page_size": page_size,
            "total_count": total,
        }
        if key == "bhp":
            units = [bhp_source_units(row) for row in rows]
            result.update(units=BHP_UNITS, bhp_units=units)
            if metric:
                result["bhp_metric"] = [bhp_metric_values(row, unit) for row, unit in zip(rows, units)]
        return result

    legacy = build_legacy_dossier(
        data_dir,
        api_well_number,
        max(page * page_size, page_size),
        100.0,
        include_production=False,
        include_completion_reconcile=False,
        include_casing_compare=False,
        include_timeline=False,
    )
    section_map = {
        "war_remarks": "war_remarks",
        "eor_completions": "eor_main",
        "geological_markers": "geological_markers",
        "perforations": "perforations",
        "war_casing_summary": "war_casing",
        "war_casing_properties": "war_casing",
        "open_hole_runs": "open_hole_logging",
        "open_hole_tools": "open_hole_logging",
        "apd_casing_intervals": "apd_casing",
        "apd_casing_sections": "apd_casing",
    }
    section = legacy["sections"].get(section_map[dataset], {})
    rows = list(section.get("sample", []))
    offset = (page - 1) * page_size
    warning = (
        "This indirect dataset is returned through the normalized dossier join "
        "because it does not carry API_WELL_NUMBER directly."
    )
    return {
        "dataset": dataset,
        "rows": rows[offset : offset + page_size],
        "page": page,
        "page_size": page_size,
        "total_count": section.get("records", len(rows)),
        "warning": warning,
        "warnings": [warning],
    }


def _well_approval_rows(
    data_dir: Path,
    api_well_number: str,
    sample_limit: int,
) -> dict[str, Any]:
    if not parquet_path(data_dir, "asset_approvals").is_file():
        return {
            "records": None,
            "sample": [],
            "warnings": [f"Missing optional dataset: {DATASETS['asset_approvals']}"],
        }
    frame = duckdb_df(
        f"""
        SELECT *
        FROM {parquet_sql(data_dir, "asset_approvals")}
        WHERE LOWER(asset_type) = 'well'
          AND regexp_replace(CAST(asset_identifier AS VARCHAR), '[^0-9]', '', 'g') = ?
        ORDER BY event_date DESC NULLS LAST, approval_event_id
        """,
        [norm_api(api_well_number)],
    )
    return {"records": int(len(frame)), "sample": top_rows(frame, None, sample_limit)}


def well_relationships(
    data_dir: Path,
    api_well_number: str,
    sample_limit: int,
) -> dict[str, Any]:
    """Resolve operator, field, lease, and platform links without map fields."""
    _require(data_dir, "boreholes")
    frame = duckdb_df(
        f"""
        SELECT
            NULLIF(NULLIF(TRIM(COMPANY_NAME), ''), 'UNKNOWN') AS operator_name,
            NULLIF(NULLIF(TRIM(FIELD), ''), 'UNKNOWN') AS field_code,
            NULLIF(NULLIF(TRIM("OPERATOR FIELD"), ''), 'UNKNOWN') AS field_name,
            NULLIF(NULLIF(TRIM(SURF_LEASE_NUMBER), ''), 'UNKNOWN')
                AS surface_lease_number,
            NULLIF(NULLIF(TRIM(SURF_AREA_CODE), ''), 'UNKNOWN') AS surface_area,
            NULLIF(NULLIF(TRIM(SURF_BLOCK_NUMBER), ''), 'UNKNOWN') AS surface_block,
            NULLIF(NULLIF(TRIM(BOTM_LEASE_NUMBER), ''), 'UNKNOWN')
                AS bottom_lease_number,
            NULLIF(NULLIF(TRIM(BOTM_AREA_CODE), ''), 'UNKNOWN') AS bottom_area,
            NULLIF(NULLIF(TRIM(BOTM_BLOCK_NUMBER), ''), 'UNKNOWN') AS bottom_block
        FROM {parquet_sql(data_dir, "boreholes")}
        WHERE API_WELL_NUMBER = ?
        LIMIT 1
        """,
        [api_well_number],
    )
    if frame.empty:
        return {
            "records": 0,
            "operator": None,
            "field": None,
            "surface_location": None,
            "bottom_location": None,
            "leases": [],
            "platforms": [],
            "warnings": [],
        }

    well = _records(frame)[0]
    warnings: list[str] = []
    operator = None
    if well.get("operator_name"):
        if parquet_path(data_dir, "company_all").is_file():
            companies = duckdb_df(
                f"""
                SELECT DISTINCT
                    MMS_COMPANY_NUM AS company_number,
                    BUS_ASC_NAME AS name,
                    MMS_START_DATE AS start_date,
                    MMS_TERM_DATE AS term_date
                FROM {parquet_sql(data_dir, "company_all")}
                WHERE UPPER(TRIM(BUS_ASC_NAME)) = UPPER(TRIM(?))
                ORDER BY MMS_TERM_DATE NULLS FIRST, MMS_START_DATE DESC NULLS LAST
                LIMIT 1
                """,
                [well["operator_name"]],
            )
            operator = (
                _records(companies)[0]
                if not companies.empty
                else {
                    "name": well["operator_name"],
                    "company_number": None,
                    "start_date": None,
                    "term_date": None,
                }
            )
        else:
            warnings.append(f"Missing optional dataset: {DATASETS['company_all']}")
            operator = {
                "name": well["operator_name"],
                "company_number": None,
                "start_date": None,
                "term_date": None,
            }

    roles_by_lease: dict[str, list[str]] = {}
    for role, key in (
        ("surface", "surface_lease_number"),
        ("bottom", "bottom_lease_number"),
    ):
        lease_number = well.get(key)
        if lease_number:
            roles_by_lease.setdefault(str(lease_number), []).append(role)

    lease_rows: list[dict[str, Any]] = []
    if roles_by_lease and parquet_path(data_dir, "lease_data").is_file():
        placeholders = ", ".join("?" for _ in roles_by_lease)
        leases = duckdb_df(
            f"""
            SELECT
                TRIM(LEASE_NUMBER) AS lease_number,
                LEASE_STATUS_CODE AS status,
                LEASE_EFFECTIVE_DATE AS effective_date,
                LEASE_EXPIRATION_DATE AS expiration_date,
                AREA_CODE AS area,
                BLOCK_NUMBER AS block,
                NUMBER_OF_PLATFORMS AS platform_count,
                FIRST_PRODUCTION_DATE AS first_production_date
            FROM {parquet_sql(data_dir, "lease_data")}
            WHERE TRIM(LEASE_NUMBER) IN ({placeholders})
            """,
            list(roles_by_lease),
        )
        by_number = {
            str(row["lease_number"]): row
            for row in _records(leases)
        }
        for lease_number, roles in roles_by_lease.items():
            row = by_number.get(
                lease_number,
                {
                    "lease_number": lease_number,
                    "status": None,
                    "effective_date": None,
                    "expiration_date": None,
                    "area": None,
                    "block": None,
                    "platform_count": None,
                    "first_production_date": None,
                },
            )
            row["roles"] = roles
            lease_rows.append(row)
    elif roles_by_lease:
        warnings.append(f"Missing optional dataset: {DATASETS['lease_data']}")
        lease_rows = [
            {"lease_number": lease_number, "roles": roles}
            for lease_number, roles in roles_by_lease.items()
        ]

    platform_rows: list[dict[str, Any]] = []
    locations = [coordinate_columns(data_dir, key, warnings=warnings)[0] for key in ("boreholes", "structures")]
    if "NULL::DOUBLE" not in locations:
        platforms = duckdb_df(
            f"""
            SELECT DISTINCT
                structure.STRUCTURE_NAME AS structure_name,
                structure.STRUCTURE_NUMBER AS structure_number,
                structure.COMPLEX_ID_NUM AS complex_id,
                structure.STRUC_TYPE_CODE AS structure_type,
                structure.BUS_ASC_NAME AS operator_name,
                structure.LEASE_NUMBER AS lease_number,
                structure.REMOVAL_DATE AS removal_date,
                structure.WATER_DEPTH AS water_depth_ft,
                structure.LATITUDE_WGS84 AS latitude,
                structure.LONGITUDE_WGS84 AS longitude,
                round(({platform_distance_sql("borehole", "structure")}), 4) AS distance_miles
            FROM {parquet_sql(data_dir, "boreholes")} AS borehole
            JOIN {parquet_sql(data_dir, "structures")} AS structure
              ON {nearby_platform_sql("borehole", "structure")}
            WHERE borehole.API_WELL_NUMBER = ?
            ORDER BY distance_miles, structure_name, structure_number
            LIMIT ?
            """,
            [api_well_number, sample_limit],
        )
        platform_rows = _records(platforms)

    field = (
        {"code": well.get("field_code"), "name": well.get("field_name")}
        if well.get("field_code") or well.get("field_name")
        else None
    )
    return {
        "records": (
            int(operator is not None)
            + int(field is not None)
            + len(lease_rows)
            + len(platform_rows)
        ),
        "operator": operator,
        "field": field,
        "surface_location": {
            "lease_number": well.get("surface_lease_number"),
            "area": well.get("surface_area"),
            "block": well.get("surface_block"),
        },
        "bottom_location": {
            "lease_number": well.get("bottom_lease_number"),
            "area": well.get("bottom_area"),
            "block": well.get("bottom_block"),
        },
        "leases": lease_rows,
        "platforms": platform_rows,
        "warnings": warnings,
    }


def _raw_counts(data_dir: Path, api_well_number: str) -> dict[str, int | None]:
    counts: dict[str, int | None] = {}
    for name, (key, api_column) in RAW_DATASETS.items():
        if not parquet_path(data_dir, key).is_file():
            counts[name] = None
            continue
        if api_column is None:
            counts[name] = None
            continue
        frame = duckdb_df(
            f"""
            SELECT COUNT(*) AS count
            FROM {parquet_sql(data_dir, key)}
            WHERE regexp_replace(CAST("{api_column}" AS VARCHAR), '[^0-9]', '', 'g') = ?
            """,
            [norm_api(api_well_number)],
        )
        counts[name] = int(frame.iloc[0]["count"])
    return counts


def correction_detail(item: dict[str, Any]) -> dict[str, Any]:
    """Keep the manual decision separate from independent supporting records."""
    references = item["evidence"]
    reason = item["reason"]
    if f"Direct instruction: {reason}" in references:
        reason = "Manual correction"
    return {"id": item["id"], "reason": reason,
            "evidence": [ref for ref in references if not ref.startswith("Direct instruction: ")]}


def well_corrections(data_dir: Path, api: str, header: dict[str, Any]) -> dict[str, Any]:
    """Only expose applied changes for this API and the published data release."""
    try:
        state = json.loads((data_dir / ".etl_state.json").read_bytes())
        manifest = publication_metadata((data_dir / "pipeline_manifest.json").read_bytes())
        published = manifest["completed_at"]
        tasks = {name: state["tasks"].get(name, {}) for name in ("boreholes", "trajectory")}
        if not any("corrections" in task for task in tasks.values()):
            raise ValueError("this release lacks well correction history")
        records = []
        for name, task in tasks.items():
            if "corrections" not in task:
                continue
            if task.get("published_at") != published:
                raise ValueError("correction history and data releases differ")
            for item in task["corrections"]:
                if item["outcome"] != "applied" or item["key"]["API_WELL_NUMBER"] != api:
                    continue
                record = {**correction_detail(item), "dataset": item["dataset"]}
                record.update(published_at=published, source=".etl_state.json")
                if name == "trajectory":
                    record["run"] = item["key"]["run"]
                else:
                    changes = {}
                    for field, value in item["effective"].items():
                        original = item["source"][field]
                        if original == value:
                            continue
                        actual = header.get(field)
                        if isinstance(actual, pd.Timestamp):
                            actual = actual.date().isoformat()
                        if actual != value:
                            raise ValueError(f"{field} differs from the published correction")
                        changes[field] = {"reported": original, "effective": value}
                    record["changes"] = changes
                records.append(record)
        return {"corrections": records}
    except FileNotFoundError:
        reason = "the data folder lacks correction history or its publication manifest"
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        reason = str(error)
    return {"corrections": None, "warnings": [f"Correction evidence unavailable: {reason}."]}


def build_dossier(
    data_dir: Path,
    api_well_number: str,
    sample_limit: int,
    *,
    sections: list[str] | None = None,
    min_step: float = DEFAULT_MD_SPACING_FT,
) -> dict[str, Any]:
    legacy = build_legacy_dossier(
        data_dir,
        api_well_number,
        sample_limit,
        min_step,
        include_production=True,
        include_completion_reconcile=True,
        include_casing_compare=True,
        include_timeline=True,
    )
    section_data = dict(legacy["sections"])
    applications = well_applications(data_dir, api_well_number, sample_limit)
    documents = well_documents(data_dir, api_well_number, sample_limit)
    legacy_timeline = section_data.get("timeline", {}).get("sample", [])
    section_data["relationships"] = well_relationships(
        data_dir,
        api_well_number,
        sample_limit,
    )
    section_data["ownership"] = dict(section_data.get("lease_information", {}))
    if not sections or "ownership" in sections:
        from well_research_well_context import well_ownership
        from well_research_flow import flow_context

        ownership = well_ownership(data_dir, api_well_number, 1, sample_limit)
        lease_numbers = [row["lease_number"] for row in ownership.get("lease_summary", []) if row.get("lease_number")]
        flow_data, flow_coverage, flow_warnings = flow_context(data_dir, lease_numbers)
        ownership["flow_context"] = flow_data
        ownership["flow_coverage"] = flow_coverage
        ownership["warnings"] = list(dict.fromkeys([*ownership.get("warnings", []), *flow_warnings]))
        ownership["records"] = len(ownership.get("lease_summary", []))
        section_data["ownership"] = ownership
    if not sections or "production_streams" in sections or "production" in sections:
        from well_research_production_queries import well_production

        production = well_production(data_dir, api_well_number)
        section_data["production_streams"] = {
            "records": len(production.get("streams", [])),
            "summary": production.get("summary"),
            "streams": production.get("streams", []),
            "warnings": production.get("warnings", []),
        }
        if "production" in section_data:
            section_data["production"]["streams"] = production.get("streams", [])
            section_data["production"]["warnings"] = production.get("warnings", [])
    section_data["trajectory"] = {
        "records": section_data.get("azimuth_dls", {}).get("records", 0),
        "stations": section_data.get("azimuth_dls", {}).get("sample", []),
        "metrics": section_data.get("wellpath_metrics", {}).get("sample", []),
    }
    section_data["casing"] = {
        "records": sum(
            int(section_data.get(name, {}).get("records") or 0)
            for name in ("apd_casing", "war_casing")
        ),
        "planned_apd": section_data.get("apd_casing", {}).get("sample", []),
        "actual_war": section_data.get("war_casing", {}).get("sample", []),
        "reconciliation": section_data.get("casing_comparison", {}),
        "guardrail": (
            "APD casing is planned; WAR casing is reported actual work. "
            "Do not merge them as one physical casing record."
        ),
    }
    section_data["war"] = dict(section_data.get("war_remarks", {}))
    evidence_names = (
        "eor_main",
        "geological_markers",
        "bhp_survey",
        "perforations",
        "open_hole_logging",
    )
    section_data["wellbore_evidence"] = {
        "records": sum(
            int(section_data.get(name, {}).get("records") or 0)
            for name in evidence_names
        ),
        "samples": {
            name: section_data.get(name, {}).get("sample", [])
            for name in evidence_names
        },
        "trajectory": section_data["trajectory"],
    }
    if not sections or "wellbore_evidence" in sections:
        from well_research_well_context import well_wellbore

        section_data["wellbore_evidence"] = well_wellbore(data_dir, api_well_number)
    section_data["applications"] = applications
    section_data["permits"] = well_applications(
        data_dir,
        api_well_number,
        sample_limit,
        source_family="APD",
    )
    section_data["documents"] = documents
    section_data["approvals"] = _well_approval_rows(data_dir, api_well_number, sample_limit)
    section_data["timeline"] = well_timeline(
        data_dir,
        api_well_number,
        legacy_timeline,
        sample_limit,
    )
    section_data["raw_dataset_counts"] = {
        "records": len(RAW_DATASETS),
        "counts": _raw_counts(data_dir, api_well_number),
    }
    decommissioning = build_decom_research(
        data_dir=data_dir,
        lease=None,
        api=api_well_number,
        area=None,
        block=None,
        min_cost=None,
        cost_case="p90",
        pa_adjustment=None,
        limit=sample_limit,
    )
    decommissioning["records"] = sum(
        int(value or 0)
        for value in decommissioning.get("summary", {}).values()
    )
    section_data["decommissioning"] = decommissioning
    if sections:
        unknown = sorted(set(sections) - set(section_data))
        if unknown:
            raise ValueError(
                f"Unknown dossier sections: {', '.join(unknown)}. "
                f"Use one or more of: {', '.join(sorted(section_data))}"
            )
        section_data = {name: section_data[name] for name in sections}

    def bound_lists(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: bound_lists(item) for key, item in value.items()}
        if isinstance(value, list):
            rows = (
                value[:sample_limit]
                if any(isinstance(item, dict) for item in value)
                else value
            )
            return [bound_lists(item) for item in rows]
        return value

    section_data = bound_lists(section_data)
    return {
        "api_well_number": api_well_number,
        "identity": legacy["identity"],
        **well_corrections(data_dir, api_well_number, legacy["identity"]),
        "availability": {
            name: section.get("records")
            for name, section in section_data.items()
            if isinstance(section, dict)
        },
        "sections": section_data,
    }


def doctor(data_dir: Path, *, check_publication: bool = False) -> dict[str, Any]:
    datasets = []
    missing_required = []
    invalid_required = []
    for key, spec in DATASET_CATALOG.items():
        path = data_dir / spec["filename"]
        row = {
            "key": key,
            "filename": spec["filename"],
            "family": spec["family"],
            "required": bool(spec["required"]),
            "status": "missing",
            "record_count": None,
            "missing_columns": [],
        }
        if path.is_file():
            try:
                columns = duckdb_df(
                    f"DESCRIBE SELECT * FROM {parquet_sql(data_dir, key)}"
                )["column_name"].astype(str).tolist()
                missing_columns = sorted(set(spec["required_columns"]) - set(columns))
                row["missing_columns"] = missing_columns
                row["record_count"] = _count(data_dir, key)
                row["status"] = "invalid" if missing_columns else "available"
            except Exception as error:
                row["status"] = "invalid"
                row["error"] = str(error)
        if spec["required"] and row["status"] == "missing":
            missing_required.append(key)
        if spec["required"] and row["status"] == "invalid":
            invalid_required.append(key)
        datasets.append(row)
    unregistered = sorted(
        path.name for path in data_dir.glob("*.parquet")
        if path.name not in set(DATASETS.values())
    )
    publication = None
    if check_publication:
        publication = publication_audit(data_dir)
    return {
        "data_dir": str(data_dir),
        "ok": not missing_required and not invalid_required and (publication is None or publication["ok"]),
        "required_dataset_count": sum(bool(spec["required"]) for spec in DATASET_CATALOG.values()),
        "available_dataset_count": sum(row["status"] == "available" for row in datasets),
        "missing_required": missing_required,
        "invalid_required": invalid_required,
        "datasets": datasets,
        "unregistered_parquet_files": unregistered,
        "publication": publication,
    }


def publication_metadata(raw: bytes) -> dict[str, Any]:
    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get("schema_version") != 1 or payload.get("status") != "success":
        raise ValueError("Manifest must be schema version 1 with success status")
    if not isinstance(payload.get("outputs"), list) or not payload.get("completed_at"):
        raise ValueError("Manifest needs an output list and completion timestamp")
    return payload


def publication_audit(data_dir: Path) -> dict[str, Any]:
    """Check an optional publication manifest without requiring an app installation."""
    manifest = data_dir / "pipeline_manifest.json"
    errors: list[str] = []
    checked = 0
    try:
        payload = publication_metadata(manifest.read_bytes())
        outputs = payload["outputs"]
        if payload.get("output_count") != len(outputs):
            errors.append("Manifest output_count does not match its output list")
        for output in outputs:
            name = output.get("file") if isinstance(output, dict) else None
            if not isinstance(name, str) or Path(name).name != name or not name.endswith(".parquet"):
                errors.append(f"Invalid manifest Parquet name: {name}")
                continue
            path = (data_dir / name).resolve()
            if path.parent != data_dir.resolve() or not path.is_file():
                errors.append(f"Published file missing: {name}")
                continue
            try:
                metadata = duckdb_df("DESCRIBE SELECT * FROM read_parquet(?)", [str(path)])
                count = int(duckdb_df("SELECT COUNT(*) AS n FROM read_parquet(?)", [str(path)]).iloc[0]["n"])
                if count != output.get("rows") or path.stat().st_size != output.get("bytes"):
                    errors.append(f"Rows or file size changed after publication: {name}")
                if output.get("columns") != metadata["column_name"].tolist():
                    errors.append(f"Columns changed after publication: {name}")
                checked += 1
            except Exception as error:
                errors.append(f"Cannot validate {name}: {error}")
    except (OSError, ValueError, TypeError) as error:
        errors.append(str(error))
    return {"ok": not errors, "checked_file_count": checked, "errors": errors}
