"""Standalone coverage, ownership, auction, and wellbore queries."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from well_research_bhp import BHP_UNITS, WELLBORE_FIELDS, bhp_source_units
from well_research_config import DATASETS
from well_research_core import (
    duckdb_df,
    norm_api,
    parquet_path,
    parquet_sql,
    sql_literal,
    to_jsonable,
    top_rows,
)
from well_research_lease import lease_base_ctes, status_label_expr


COVERAGE_CATEGORIES = (
    "regulatory",
    "trajectory",
    "wellbore",
    "casing",
    "production",
    "applications",
    "documents",
)

COVERAGE_DATASETS = (
    "war_main",
    "azimuth",
    "eor_main",
    "eor_completions",
    "eor_geomarkers",
    "eor_perf",
    "eor_hydrocarbon_intervals",
    "bhp",
    "open_hole_runs",
    "apd_main",
    "apd_casing_intervals",
    "war_tubular",
    "production",
    "apm_applications",
    "frs",
    "application_attachments",
)

OWNERSHIP_SOURCE_DATASETS = (
    "boreholes",
    "lease_data",
    "lease_owner",
    "lease_owner_designated_operator",
    "company_all",
    "lease_auction_leases",
    "lease_auction_bids",
)

WELLBORE_SOURCE_DATASETS = (
    "eor_main",
    "eor_completions",
    "eor_geomarkers",
    "bhp",
    "eor_perf",
    "eor_hydrocarbon_intervals",
    "eor_hcbearing_completions",
    "war_main",
    "open_hole_runs",
    "open_hole_tools",
)


def _exists(data_dir: Path, key: str) -> bool:
    return parquet_path(data_dir, key).is_file()


def _records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    return to_jsonable(top_rows(frame, None, len(frame)))


def _source_status(data_dir: Path, keys: Iterable[str]) -> list[dict[str, Any]]:
    return [
        {
            "dataset": DATASETS[key],
            "status": "available" if _exists(data_dir, key) else "missing",
        }
        for key in dict.fromkeys(keys)
    ]


def _normalized_api_expr(column: str) -> str:
    return (
        f"regexp_replace(TRIM(CAST({column} AS VARCHAR)), "
        "'[^0-9]', '', 'g')"
    )


def _api_match_condition(column: str) -> str:
    normalized = _normalized_api_expr(column)
    return (
        f"({normalized} = ? OR starts_with({normalized}, ?) "
        f"OR ends_with({normalized}, ?))"
    )


def mixed_timestamp_sql(column: str) -> str:
    return (
        f"COALESCE(TRY_CAST({column} AS TIMESTAMP), "
        f"TRY_STRPTIME(CAST({column} AS VARCHAR), '%m/%d/%Y %I:%M:%S %p'), "
        f"TRY_STRPTIME(CAST({column} AS VARCHAR), '%m/%d/%Y'))"
    )


def has_apd_id_sql(column: str) -> str:
    return rf"COALESCE(regexp_matches({column}::VARCHAR, '[^[:space:]\p{{Z}}]'), FALSE)"


def canonical_apd_sql(data_dir: Path) -> str:
    """Resolve permit ownership before filtering by API. Blank IDs stay local to each well."""
    path = sql_literal(parquet_path(data_dir, "apd_main").as_posix())
    return f"""
        SELECT * EXCLUDE (file_row_number), count(*) OVER permit AS source_duplicate_count
        FROM read_parquet({path}, file_row_number=true)
        WINDOW permit AS (
            PARTITION BY SN_APD::VARCHAR,
                CASE WHEN NOT {has_apd_id_sql("SN_APD")} THEN API_WELL_NUMBER::VARCHAR END
        )
        QUALIFY row_number() OVER (
            permit ORDER BY {mixed_timestamp_sql("APD_STATUS_DT")} DESC NULLS LAST,
                            {mixed_timestamp_sql("APD_SUB_STATUS_DT")} DESC NULLS LAST, file_row_number
        ) = 1
    """


def application_documents_sql(data_dir: Path, permits: str | None) -> str:
    attachments = parquet_sql(data_dir, "application_attachments")
    if permits is None:
        return f"SELECT * FROM {attachments}"
    # An unmatched document keeps its indexed API. A known permit may have lost its API.
    return f"""
        SELECT doc.* REPLACE (
            CASE WHEN permit.SN_APD IS NULL THEN doc.api_well_number::VARCHAR
                 ELSE permit.API_WELL_NUMBER::VARCHAR END AS api_well_number
        )
        FROM {attachments} AS doc
        LEFT JOIN {permits} AS permit
             ON CASE WHEN doc.parent_type = 'APD' THEN doc.parent_id::VARCHAR END = permit.SN_APD::VARCHAR
            AND {has_apd_id_sql("permit.SN_APD")}
    """


def well_data_coverage(
    data_dir: Path,
    api_well_numbers: list[str],
) -> dict[str, dict[str, Any]]:
    """Return the app's seven evidence-category counts for each requested API."""
    api_values = list(
        dict.fromkeys(
            normalized
            for value in api_well_numbers
            if (normalized := norm_api(value))
        )
    )
    if not api_values:
        return {}

    counts: dict[str, dict[str, int | None]] = {
        api: {category: None for category in COVERAGE_CATEGORIES}
        for api in api_values
    }
    unions: list[str] = []
    known_categories: set[str] = set()

    def source(key: str) -> str | None:
        return parquet_sql(data_dir, key) if _exists(data_dir, key) else None

    def add_direct(category: str, key: str, api_column: str) -> None:
        dataset = source(key)
        if dataset is None:
            return
        known_categories.add(category)
        unions.append(
            f"""
            SELECT
                '{category}' AS category,
                {_normalized_api_expr(api_column)} AS api_well_number
            FROM {dataset}
            WHERE {api_column} IS NOT NULL
            """
        )

    def add_joined(category: str, keys: tuple[str, ...], query: str) -> None:
        datasets = tuple(source(key) for key in keys)
        if any(dataset is None for dataset in datasets):
            return
        known_categories.add(category)
        unions.append(query.format(*datasets))

    add_direct("regulatory", "war_main", "API_WELL_NUMBER")
    add_direct("trajectory", "azimuth", '"API Number"')
    add_direct("wellbore", "eor_main", "API_WELL_NUMBER")
    add_joined(
        "wellbore",
        ("eor_completions", "eor_main"),
        f"""
        SELECT 'wellbore' AS category,
               {_normalized_api_expr('parent.API_WELL_NUMBER')} AS api_well_number
        FROM {{}} AS child
        JOIN {{}} AS parent ON child.SN_EOR_FK = parent.SN_EOR
        WHERE parent.API_WELL_NUMBER IS NOT NULL
        """,
    )
    add_joined(
        "wellbore",
        ("eor_geomarkers", "eor_main"),
        f"""
        SELECT 'wellbore' AS category,
               {_normalized_api_expr('parent.API_WELL_NUMBER')} AS api_well_number
        FROM {{}} AS child
        JOIN {{}} AS parent ON child.SN_EOR_FK = parent.SN_EOR
        WHERE parent.API_WELL_NUMBER IS NOT NULL
        """,
    )
    add_joined(
        "wellbore",
        ("eor_perf", "eor_completions", "eor_main"),
        f"""
        SELECT 'wellbore' AS category,
               {_normalized_api_expr('parent.API_WELL_NUMBER')} AS api_well_number
        FROM {{}} AS child
        JOIN {{}} AS completion
          ON child.SN_EOR_WELL_COMP_FK = completion.SN_EOR_WELL_COMP
        JOIN {{}} AS parent ON completion.SN_EOR_FK = parent.SN_EOR
        WHERE parent.API_WELL_NUMBER IS NOT NULL
        """,
    )
    add_joined(
        "wellbore",
        ("eor_hydrocarbon_intervals", "eor_main"),
        f"""
        SELECT 'wellbore' AS category,
               {_normalized_api_expr('parent.API_WELL_NUMBER')} AS api_well_number
        FROM {{}} AS child
        JOIN {{}} AS parent ON child.SN_EOR_FK = parent.SN_EOR
        WHERE parent.API_WELL_NUMBER IS NOT NULL
        """,
    )
    add_direct("wellbore", "bhp", "API_WELL_NUMBER")
    add_joined(
        "wellbore",
        ("open_hole_runs", "war_main"),
        f"""
        SELECT 'wellbore' AS category,
               {_normalized_api_expr('parent.API_WELL_NUMBER')} AS api_well_number
        FROM {{}} AS child
        JOIN {{}} AS parent ON child.SN_WAR_FK = parent.SN_WAR
        WHERE parent.API_WELL_NUMBER IS NOT NULL
        """,
    )

    apd_main = source("apd_main")
    apd_intervals = source("apd_casing_intervals")
    apd_cte = ""
    if apd_main is not None:
        apd_cte = f"""WITH canonical_apd AS MATERIALIZED (
            SELECT SN_APD, API_WELL_NUMBER
            FROM ({canonical_apd_sql(data_dir)})
        )"""
        known_categories.add("applications")
        unions.append(
            f"""
            SELECT 'applications' AS category,
                   {_normalized_api_expr('API_WELL_NUMBER')} AS api_well_number
            FROM canonical_apd
            """
        )
    if apd_main is not None and apd_intervals is not None:
        known_categories.add("casing")
        unions.append(
            f"""
            SELECT 'casing' AS category,
                   {_normalized_api_expr('parent.API_WELL_NUMBER')} AS api_well_number
            FROM {apd_intervals} AS child
            JOIN canonical_apd AS parent ON child.SN_APD_FK = parent.SN_APD
              AND {has_apd_id_sql("parent.SN_APD")}
            """
        )

    add_joined(
        "casing",
        ("war_tubular", "war_main"),
        f"""
        SELECT 'casing' AS category,
               {_normalized_api_expr('parent.API_WELL_NUMBER')} AS api_well_number
        FROM {{}} AS child
        JOIN {{}} AS parent ON child.SN_WAR_FK = parent.SN_WAR
        WHERE parent.API_WELL_NUMBER IS NOT NULL
        """,
    )
    add_direct("production", "production", '"Api Well Number"')
    add_direct("applications", "apm_applications", "api_well_number")
    add_direct("documents", "frs", "API")
    if _exists(data_dir, "application_attachments"):
        known_categories.add("documents")
        documents = application_documents_sql(data_dir, "canonical_apd" if apd_cte else None)
        unions.append(f"""
            SELECT 'documents' AS category, {_normalized_api_expr('api_well_number')} AS api_well_number
            FROM ({documents})
        """)

    for category_counts in counts.values():
        for category in known_categories:
            category_counts[category] = 0

    if unions:
        placeholders = ", ".join("?" for _ in api_values)
        rows = duckdb_df(
            f"""
            {apd_cte}
            SELECT category, api_well_number, COUNT(*) AS record_count
            FROM ({' UNION ALL '.join(unions)}) AS coverage_record
            WHERE api_well_number IN ({placeholders})
            GROUP BY category, api_well_number
            """,
            api_values,
        )
        for row in _records(rows):
            api = row["api_well_number"]
            category = row["category"]
            if api in counts and category in counts[api]:
                counts[api][category] = int(row["record_count"])

    return {
        api: {
            "available_category_count": sum(
                value is not None and value > 0
                for value in category_counts.values()
            ),
            "known_category_count": sum(
                value is not None for value in category_counts.values()
            ),
            "categories": category_counts,
        }
        for api, category_counts in counts.items()
    }


def well_ownership(
    data_dir: Path,
    api: str,
    history_page: int = 1,
    history_page_size: int = 50,
) -> dict[str, Any]:
    """Return complete lease/current-owner data and a page per lease of history."""
    if history_page < 1:
        raise ValueError("history_page must be at least 1")
    if history_page_size < 1:
        raise ValueError("history_page_size must be at least 1")

    api_value = norm_api(api)
    core_keys = (
        "boreholes",
        "lease_data",
        "lease_owner",
        "lease_owner_designated_operator",
        "company_all",
    )
    missing_core = [key for key in core_keys if not _exists(data_dir, key)]
    warnings: list[str] = []
    if missing_core:
        warnings.append(
            "Ownership is unknown because required datasets are missing: "
            + ", ".join(DATASETS[key] for key in missing_core)
            + "."
        )
        return {
            "api_well_number": api_value,
            "lease_summary": None,
            "current_owners": None,
            "assignment_history": None,
            "assignment_history_total_counts": None,
            "history_page": history_page,
            "history_page_size": history_page_size,
            "auction_context": None,
            "limitations": [],
            "units": {
                "ownership_percentage": "pct",
                "percent_interest": "pct",
                "bid_amount": "USD",
                "bid_per_unit": "USD per area unit as reported",
            },
            "source_datasets": _source_status(data_dir, OWNERSHIP_SOURCE_DATASETS),
            "warnings": warnings,
        }
    if not api_value:
        raise ValueError("api must contain digits")

    params = [api_value, api_value, api_value]
    base_ctes = lease_base_ctes(data_dir)
    lease_summary = duckdb_df(
        f"""
        {base_ctes}
        SELECT
            lease_roles.lease_role AS lease_role,
            lease_roles.lease_number AS lease_number,
            lease_roles.area_code AS area,
            lease_roles.block_number AS block,
            lease_roles.WELL_NAME AS well_name,
            lease_roles.WELL_NAME_SUFFIX AS well_name_suffix,
            lease_data.LEASE_STATUS_CODE AS lease_status,
            lease_data.LEASE_EFFECTIVE_DATE AS lease_effective_date,
            lease_data.LEASE_EXPIRATION_DATE AS lease_expiration_date,
            lease_data.CURRENT_AREA AS current_area,
            lease_data.ROYALTY_RATE AS royalty_rate
        FROM lease_roles
        LEFT JOIN {parquet_sql(data_dir, 'lease_data')} AS lease_data
          ON lease_roles.lease_number = lease_data.LEASE_NUMBER
        ORDER BY
            CASE lease_roles.lease_role WHEN 'Surface' THEN 1 ELSE 2 END,
            lease_roles.lease_number
        """,
        params,
    )
    current_owners = duckdb_df(
        f"""
        {base_ctes},
        current_owner_records AS (
            SELECT
                owner.LEASE_NUMBER,
                owner.MMS_COMPANY_NUM,
                owner.ASSIGNMENT_PCT,
                owner.ASGN_STATUS_CODE,
                owner.ASGN_APRV_DATE,
                owner.ASGN_EFF_DATE,
                owner.OWNER_GROUP_CODE,
                MAX(owner.LEASE_DESIG_DATE) AS LEASE_DESIG_DATE,
                STRING_AGG(
                    DISTINCT NULLIF(TRIM(owner.OPERATOR_NUM), ''),
                    '; ' ORDER BY NULLIF(TRIM(owner.OPERATOR_NUM), '')
                ) AS OPERATOR_NUM,
                STRING_AGG(
                    DISTINCT COALESCE(
                        operator_company.BUS_ASC_NAME,
                        NULLIF(TRIM(owner.OPERATOR_NUM), '')
                    ),
                    '; ' ORDER BY COALESCE(
                        operator_company.BUS_ASC_NAME,
                        NULLIF(TRIM(owner.OPERATOR_NUM), '')
                    )
                ) AS OPERATOR_NAME
            FROM {parquet_sql(data_dir, 'lease_owner_designated_operator')} AS owner
            INNER JOIN selected_leases
              ON owner.LEASE_NUMBER = selected_leases.lease_number
            LEFT JOIN company_latest AS operator_company
              ON owner.OPERATOR_NUM = operator_company.MMS_COMPANY_NUM
            WHERE owner.ASGN_STATUS_CODE = 'C'
            GROUP BY
                owner.LEASE_NUMBER,
                owner.MMS_COMPANY_NUM,
                owner.ASSIGNMENT_PCT,
                owner.ASGN_STATUS_CODE,
                owner.ASGN_APRV_DATE,
                owner.ASGN_EFF_DATE,
                owner.OWNER_GROUP_CODE
        )
        SELECT
            owner.LEASE_NUMBER AS lease_number,
            owner.MMS_COMPANY_NUM AS owner_company_number,
            COALESCE(owner_company.BUS_ASC_NAME, owner.MMS_COMPANY_NUM)
                AS owner_company,
            owner.ASSIGNMENT_PCT AS ownership_percentage,
            {status_label_expr('owner.ASGN_STATUS_CODE')} AS assignment_status,
            owner.ASGN_APRV_DATE AS assignment_approval_date,
            owner.ASGN_EFF_DATE AS assignment_effective_date,
            owner.LEASE_DESIG_DATE AS lease_designation_date,
            owner.OPERATOR_NUM AS designated_operator_number,
            owner.OPERATOR_NAME AS designated_operator,
            owner.OWNER_GROUP_CODE AS owner_group
        FROM current_owner_records AS owner
        LEFT JOIN company_latest AS owner_company
          ON owner.MMS_COMPANY_NUM = owner_company.MMS_COMPANY_NUM
        ORDER BY
            owner.LEASE_NUMBER,
            owner.OWNER_GROUP_CODE,
            owner.ASSIGNMENT_PCT DESC,
            owner_company
        """,
        params,
    )
    assignment_history = duckdb_df(
        f"""
        {base_ctes}
        SELECT DISTINCT
            owner.LEASE_NUMBER AS lease_number,
            owner.MMS_COMPANY_NUM AS owner_company_number,
            COALESCE(company_latest.BUS_ASC_NAME, owner.MMS_COMPANY_NUM)
                AS owner_company,
            owner.ASSIGNMENT_PCT AS ownership_percentage,
            {status_label_expr('owner.ASGN_STATUS_CODE')} AS assignment_status,
            owner.ASGN_APRV_DATE AS assignment_approval_date,
            owner.ASGN_EFF_DATE AS assignment_effective_date,
            owner.ASGN_TERM_DATE AS assignment_termination_date,
            owner.OWNER_GROUP_CODE AS owner_group,
            owner.SN_LSE_OWNER AS lease_owner_serial
        FROM {parquet_sql(data_dir, 'lease_owner')} AS owner
        INNER JOIN selected_leases
          ON owner.LEASE_NUMBER = selected_leases.lease_number
        LEFT JOIN company_latest
          ON owner.MMS_COMPANY_NUM = company_latest.MMS_COMPANY_NUM
        ORDER BY
            owner.LEASE_NUMBER,
            CASE owner.ASGN_STATUS_CODE WHEN 'C' THEN 1 WHEN 'T' THEN 2 ELSE 3 END,
            owner.ASGN_APRV_DATE DESC NULLS LAST,
            owner.ASGN_EFF_DATE DESC NULLS LAST,
            owner_company
        """,
        params,
    )

    history_offset = (history_page - 1) * history_page_size
    history_total_counts: dict[str, int] = {}
    history_pages: list[pd.DataFrame] = []
    if not assignment_history.empty:
        for lease_number, lease_history in assignment_history.groupby(
            "lease_number", sort=False
        ):
            lease_key = str(lease_number)
            history_total_counts[lease_key] = len(lease_history)
            page_rows = lease_history.iloc[
                history_offset : history_offset + history_page_size
            ]
            if not page_rows.empty:
                history_pages.append(page_rows)
    paged_history = (
        pd.concat(history_pages, ignore_index=True)
        if history_pages
        else assignment_history.iloc[0:0]
    )

    summary_rows = _records(lease_summary)
    lease_numbers = sorted(
        {
            str(row["lease_number"])
            for row in summary_rows
            if row.get("lease_number") is not None
        }
    )
    auction_context: list[dict[str, Any]] | None
    auction_keys = ("lease_auction_leases", "lease_auction_bids")
    missing_auction = [key for key in auction_keys if not _exists(data_dir, key)]
    if missing_auction:
        auction_context = None
        warnings.append(
            "Lease auction context is unknown because datasets are missing: "
            + ", ".join(DATASETS[key] for key in missing_auction)
            + "."
        )
    elif not lease_numbers:
        auction_context = []
    else:
        placeholders = ", ".join("?" for _ in lease_numbers)
        auction_rows = duckdb_df(
            f"""
            WITH bid_names AS (
                SELECT
                    *,
                    COALESCE(
                        TRY_CAST(COMPANIESMMSSTARTDATE AS TIMESTAMP),
                        TRY_STRPTIME(CAST(COMPANIESMMSSTARTDATE AS VARCHAR), '%m/%d/%Y')
                    ) AS company_name_start_date,
                    COALESCE(
                        TRY_CAST(BPMMSSTARTDATE AS TIMESTAMP),
                        TRY_STRPTIME(CAST(BPMMSSTARTDATE AS VARCHAR), '%m/%d/%Y')
                    ) AS bid_participant_start_date
                FROM {parquet_sql(data_dir, 'lease_auction_bids')}
            ),
            canonical_bids AS (
                SELECT *
                FROM bid_names
                QUALIFY ROW_NUMBER() OVER (
                    PARTITION BY
                        CAST(SN_BID_FK AS VARCHAR),
                        CAST(MMS_COMPANY_NUM AS VARCHAR)
                    ORDER BY
                        CASE
                            WHEN company_name_start_date <= bid_participant_start_date
                            THEN 0 ELSE 1
                        END,
                        CASE
                            WHEN company_name_start_date <= bid_participant_start_date
                            THEN company_name_start_date
                        END DESC NULLS LAST,
                        company_name_start_date ASC NULLS LAST,
                        BUS_ASC_NAME
                ) = 1
            )
            SELECT
                TRIM(CAST(lease.LEASE_NUMBER AS VARCHAR)) AS lease_number,
                NULLIF(TRIM(CAST(lease.SALE_NUMBER AS VARCHAR)), '') AS sale_number,
                COALESCE(
                    TRY_CAST(lease.SALE_DATE AS TIMESTAMP),
                    TRY_STRPTIME(CAST(lease.SALE_DATE AS VARCHAR), '%m/%d/%Y')
                ) AS sale_date,
                TRY_CAST(lease.BROBIDAMOUNT AS DOUBLE) AS bid_amount,
                TRY_CAST(lease.BROBIDPERUNIT AS DOUBLE) AS bid_per_unit,
                TRY_CAST(lease.ROYALTY_RATE AS DOUBLE) AS royalty_rate,
                TRY_CAST(lease.INITIAL_AREA AS DOUBLE) AS initial_area,
                TRY_CAST(lease.CURRENT_AREA AS DOUBLE) AS current_area,
                CAST(lease.BROSNBID AS VARCHAR) AS bid_group_id,
                NULLIF(TRIM(CAST(bid.MMS_COMPANY_NUM AS VARCHAR)), '')
                    AS company_number,
                NULLIF(TRIM(CAST(bid.BUS_ASC_NAME AS VARCHAR)), '') AS company_name,
                TRY_CAST(
                    REGEXP_REPLACE(
                        CAST(bid.PERCENTINTEREST AS VARCHAR),
                        '[^0-9.-]', '', 'g'
                    ) AS DOUBLE
                ) AS percent_interest,
                bid.bid_participant_start_date,
                bid.company_name_start_date
            FROM {parquet_sql(data_dir, 'lease_auction_leases')} AS lease
            LEFT JOIN canonical_bids AS bid
              ON CAST(lease.BROSNBID AS VARCHAR) = CAST(bid.SN_BID_FK AS VARCHAR)
            WHERE UPPER(TRIM(CAST(lease.LEASE_NUMBER AS VARCHAR)))
                  IN ({placeholders})
            ORDER BY
                lease.LEASE_NUMBER,
                percent_interest DESC NULLS LAST,
                company_name
            """,
            [lease.upper() for lease in lease_numbers],
        )
        auction_context = _records(auction_rows)

    return {
        "api_well_number": api_value,
        "lease_summary": summary_rows,
        "current_owners": _records(current_owners),
        "assignment_history": _records(paged_history),
        "assignment_history_total_counts": history_total_counts,
        "history_page": history_page,
        "history_page_size": history_page_size,
        "auction_context": auction_context,
        "limitations": [
            (
                "BSEE assignment rows identify current and terminated ownership "
                "records, but do not directly name legal buyer/seller pairs."
            ),
            (
                "Assignment effective dates are used for the history timeline "
                "because termination dates are often absent."
            ),
            (
                "Owner group codes identify parallel ownership sets; percentages "
                "should be compared within a group rather than summed across groups."
            ),
            (
                "High-bid participants describe the original bid group; they are "
                "not evidence of current lease ownership."
            ),
        ],
        "units": {
            "ownership_percentage": "pct",
            "percent_interest": "pct",
            "current_area": "area as reported by BSEE",
            "initial_area": "area as reported by BSEE",
            "royalty_rate": "source rate as reported; not rescaled",
            "bid_amount": "USD",
            "bid_per_unit": "USD per area unit as reported",
        },
        "source_datasets": _source_status(data_dir, OWNERSHIP_SOURCE_DATASETS),
        "warnings": warnings,
    }


def well_wellbore(data_dir: Path, api: str) -> dict[str, Any]:
    """Return complete canonical wellbore evidence groups without geometry."""
    api_value = norm_api(api)
    if not api_value:
        raise ValueError("api must contain digits")
    params = [api_value, api_value, api_value]
    warnings: list[str] = []
    groups: dict[str, list[dict[str, Any]] | None] = {}

    def available(*keys: str) -> bool:
        missing = [key for key in keys if not _exists(data_dir, key)]
        if missing:
            warnings.append(
                "A wellbore evidence group is unknown because datasets are missing: "
                + ", ".join(DATASETS[key] for key in missing)
                + "."
            )
            return False
        return True

    if available("eor_main"):
        groups["eor_records"] = _records(
            duckdb_df(
                f"""
                SELECT
                    SN_EOR AS eor_id,
                    EOR_OPERATION_CD AS operation_code,
                    BOREHOLE_STAT_CD AS borehole_status,
                    BOREHOLE_STAT_DT AS status_date,
                    OPERATIONAL_NARRATIVE AS operational_narrative,
                    SUBSEA_COMPLETION_FLAG AS subsea_completion_flag,
                    SUBSEA_PROTECTION_FLAG AS subsea_protection_flag,
                    SUBSEA_TREE_HEIGHT_AML AS subsea_tree_height_source,
                    OBSTRUCTION_TYPE_CD AS obstruction_type_code,
                    OBSTRUCTION_HEIGHT_AML AS obstruction_height_source
                FROM {parquet_sql(data_dir, 'eor_main')}
                WHERE {_api_match_condition('API_WELL_NUMBER')}
                ORDER BY BOREHOLE_STAT_DT NULLS LAST, SN_EOR
                """,
                params,
            )
        )
    else:
        groups["eor_records"] = None

    if available("eor_main", "eor_completions"):
        groups["completions"] = _records(
            duckdb_df(
                f"""
                SELECT
                    completion.SN_EOR_FK AS eor_id,
                    completion.SN_EOR_WELL_COMP AS completion_id,
                    completion.INTERVAL AS interval,
                    completion.COMP_LEASE_NUMBER AS lease_number,
                    completion.COMP_AREA_CODE AS area_code,
                    completion.COMP_BLOCK_NUMBER AS block_number,
                    completion.COMP_STATUS_CD AS status_code
                FROM {parquet_sql(data_dir, 'eor_completions')} AS completion
                JOIN {parquet_sql(data_dir, 'eor_main')} AS eor
                  ON completion.SN_EOR_FK = eor.SN_EOR
                WHERE {_api_match_condition('eor.API_WELL_NUMBER')}
                ORDER BY completion.SN_EOR_FK, completion.SN_EOR_WELL_COMP
                """,
                params,
            )
        )
    else:
        groups["completions"] = None

    if available("eor_main", "eor_geomarkers"):
        groups["geological_markers"] = _records(
            duckdb_df(
                f"""
                SELECT
                    marker.SN_EOR_FK AS eor_id,
                    marker.GEO_MARKER_NAME AS marker_name,
                    marker.TOP_MD AS top_md_ft
                FROM {parquet_sql(data_dir, 'eor_geomarkers')} AS marker
                JOIN {parquet_sql(data_dir, 'eor_main')} AS eor
                  ON marker.SN_EOR_FK = eor.SN_EOR
                WHERE {_api_match_condition('eor.API_WELL_NUMBER')}
                ORDER BY marker.TOP_MD NULLS LAST, marker.GEO_MARKER_NAME
                """,
                params,
            )
        )
    else:
        groups["geological_markers"] = None

    if available("bhp"):
        groups["bhp_surveys"] = _records(
            duckdb_df(
                f"""
                SELECT
                    FIELD_NAME_CODE AS field_code,
                    LEASE_NUMBER AS lease_number,
                    COMPLETION_NAME AS completion_name,
                    RESERVOIR_NAME AS reservoir_name,
                    BHTST_DATE AS test_date,
                    SI_TIME AS shut_in_time_source,
                    BHTST_TEMP AS temperature_source,
                    BHTST_SI_PRSS AS shut_in_pressure_source,
                    BHTST_MD AS measured_depth_ft,
                    BHTST_TVD AS tvd_ft,
                    BHTST_PRESSURE AS pressure_source,
                    REMARK AS remark,
                    REGION_CODE AS region_code
                FROM {parquet_sql(data_dir, 'bhp')}
                WHERE {_api_match_condition('API_WELL_NUMBER')}
                ORDER BY BHTST_DATE NULLS LAST, COMPLETION_NAME
                """,
                params,
            )
        )
        for row in groups["bhp_surveys"]:
            row["source_units"] = bhp_source_units(row)
    else:
        groups["bhp_surveys"] = None

    if available("eor_main", "eor_completions", "eor_perf"):
        groups["perforations"] = _records(
            duckdb_df(
                f"""
                SELECT
                    completion.SN_EOR_FK AS eor_id,
                    perforation.SN_EOR_WELL_COMP_FK AS completion_id,
                    perforation.PERF_TOP_MD AS perforation_top_md_ft,
                    perforation.PERF_BASE_MD AS perforation_base_md_ft,
                    perforation.PERF_TOP_TVD AS perforation_top_tvd_ft,
                    perforation.PERF_BOTM_TVD AS perforation_bottom_tvd_ft
                FROM {parquet_sql(data_dir, 'eor_perf')} AS perforation
                JOIN {parquet_sql(data_dir, 'eor_completions')} AS completion
                  ON perforation.SN_EOR_WELL_COMP_FK = completion.SN_EOR_WELL_COMP
                JOIN {parquet_sql(data_dir, 'eor_main')} AS eor
                  ON completion.SN_EOR_FK = eor.SN_EOR
                WHERE {_api_match_condition('eor.API_WELL_NUMBER')}
                ORDER BY perforation.PERF_TOP_MD NULLS LAST
                """,
                params,
            )
        )
    else:
        groups["perforations"] = None

    if available("eor_main", "eor_hydrocarbon_intervals"):
        completion_join = ""
        completion_count = "NULL::BIGINT AS linked_completion_count"
        if _exists(data_dir, "eor_hcbearing_completions"):
            completion_join = f"""
                LEFT JOIN {parquet_sql(data_dir, 'eor_hcbearing_completions')}
                    AS completion_link
                  ON interval.SN_HC_BEARING_INTVL
                     = completion_link.SN_HC_BEARING_INTVL_FK
            """
            completion_count = (
                "COUNT(DISTINCT completion_link.SN_EOR_WELL_COMP_FK) "
                "AS linked_completion_count"
            )
        else:
            warnings.append(
                "Hydrocarbon intervals are available, but linked completion "
                f"counts are unknown because {DATASETS['eor_hcbearing_completions']} "
                "is missing."
            )
        groups["hydrocarbon_intervals"] = _records(
            duckdb_df(
                f"""
                SELECT
                    interval.SN_HC_BEARING_INTVL AS interval_id,
                    interval.SN_EOR_FK AS eor_id,
                    interval.INTERVAL_NAME AS interval_name,
                    interval.TOP_MD AS top_md_ft,
                    interval.BOTTOM_MD AS bottom_md_ft,
                    interval.HYDROCARBON_TYPE_CD AS hydrocarbon_type_code,
                    {completion_count}
                FROM {parquet_sql(data_dir, 'eor_hydrocarbon_intervals')} AS interval
                JOIN {parquet_sql(data_dir, 'eor_main')} AS eor
                  ON interval.SN_EOR_FK = eor.SN_EOR
                {completion_join}
                WHERE {_api_match_condition('eor.API_WELL_NUMBER')}
                GROUP BY ALL
                ORDER BY interval.TOP_MD NULLS LAST, interval.INTERVAL_NAME
                """,
                params,
            )
        )
    else:
        groups["hydrocarbon_intervals"] = None

    if available("war_main", "open_hole_runs"):
        if _exists(data_dir, "open_hole_tools"):
            tool_join = f"""
                LEFT JOIN {parquet_sql(data_dir, 'open_hole_tools')} AS tool
                  ON run.SN_OPEN_HOLE = tool.SN_OPEN_HOLE_FK
            """
            tool_codes = """
                COALESCE(
                    LIST(DISTINCT tool.LOG_TOOL_TYPE_CODE ORDER BY tool.LOG_TOOL_TYPE_CODE)
                        FILTER (WHERE tool.LOG_TOOL_TYPE_CODE IS NOT NULL),
                    []
                ) AS tool_codes
            """
        else:
            tool_join = ""
            tool_codes = "NULL::VARCHAR[] AS tool_codes"
            warnings.append(
                "Open-hole runs are available, but tool codes are unknown because "
                f"{DATASETS['open_hole_tools']} is missing."
            )
        groups["open_hole_runs"] = _records(
            duckdb_df(
                f"""
                SELECT
                    run.SN_OPEN_HOLE AS open_hole_id,
                    run.SN_WAR_FK AS report_id,
                    run.BUS_ASC_NAME AS operator_name,
                    run.OPERATIONS_COMPLETED_DATE AS completed_date,
                    run.TOOL_LOGGING_METHOD_NAME AS logging_method,
                    run.LOG_INTV_TOP_MD AS interval_top_md_ft,
                    run.LOG_INTV_BOTM_MD AS interval_bottom_md_ft,
                    {tool_codes}
                FROM {parquet_sql(data_dir, 'open_hole_runs')} AS run
                JOIN {parquet_sql(data_dir, 'war_main')} AS war
                  ON run.SN_WAR_FK = war.SN_WAR
                {tool_join}
                WHERE {_api_match_condition('war.API_WELL_NUMBER')}
                GROUP BY ALL
                ORDER BY run.OPERATIONS_COMPLETED_DATE NULLS LAST, run.SN_OPEN_HOLE
                """,
                params,
            )
        )
    else:
        groups["open_hole_runs"] = None

    group_counts = {
        name: None if rows is None else len(rows)
        for name, rows in groups.items()
    }
    return {
        "api_well_number": api_value,
        **groups,
        "group_counts": group_counts,
        "records": sum(count for count in group_counts.values() if count is not None),
        "units": {
            "subsea_tree_height_source": "source units not declared",
            "obstruction_height_source": "source units not declared",
            "top_md_ft": "ft",
            "bottom_md_ft": "ft",
            "measured_depth_ft": "ft",
            "tvd_ft": "ft",
            "perforation_top_md_ft": "ft",
            "perforation_base_md_ft": "ft",
            "perforation_top_tvd_ft": "ft",
            "perforation_bottom_tvd_ft": "ft",
            "interval_top_md_ft": "ft",
            "interval_bottom_md_ft": "ft",
            **{alias: BHP_UNITS[field] for field, alias in WELLBORE_FIELDS.items()},
        },
        "source_datasets": _source_status(data_dir, WELLBORE_SOURCE_DATASETS),
        "warnings": list(dict.fromkeys(warnings)),
    }
