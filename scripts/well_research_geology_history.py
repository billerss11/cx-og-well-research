"""Structured milestones and reported production for the current Field Explorer selection."""

from __future__ import annotations

from datetime import date
from typing import Any

from well_research_sources import Sources


def _milestones(
    wells: Sources, fields: list[str], apis: list[str],
) -> list[dict[str, Any]]:
    # Read one casing snapshot per API. Never pool repeated weekly inventories.
    return wells._rows(
        f"""
        WITH selected AS (
            SELECT API_WELL_NUMBER AS api, trim(FIELD) AS field_code,
                   WELL_SPUD_DATE::DATE AS spud_date, TOTAL_DEPTH_DATE::DATE AS td_date,
                   CASE WHEN isfinite(BH_TOTAL_MD) AND BH_TOTAL_MD > 0 THEN BH_TOTAL_MD END AS total_md_ft
            FROM read_parquet('{wells._dataset("df_boreholes.parquet")}')
            WHERE trim(FIELD) IN (SELECT unnest(?::VARCHAR[]))
              AND API_WELL_NUMBER IN (SELECT unnest(?::VARCHAR[]))
        ), reports AS (
            SELECT s.api, w.SN_WAR AS war_id, w.WAR_START_DT::DATE AS started,
                   w.WAR_END_DT::DATE AS ended, nullif(trim(w.RIG_NAME), '') AS rig,
                   trim(p.WELL_ACTIVITY_CD) AS activity, try_cast(p.DRILLING_MD AS DOUBLE) AS md_ft
            FROM selected s
            JOIN read_parquet('{wells._dataset("df_WAR_main.parquet")}') w
              ON s.api = w.API_WELL_NUMBER
            JOIN read_parquet('{wells._dataset("raw_war_main_prop.parquet")}') p
              ON trim(p.SN_WAR) = w.SN_WAR
            WHERE w.date_sequence_valid AND (s.spud_date IS NULL OR w.WAR_END_DT::DATE >= s.spud_date)
              AND trim(p.WELL_ACTIVITY_CD) IN ('DRL', 'ST', 'DSI')
        ), stages AS (
            SELECT api, first(rig ORDER BY started, ended, war_id) FILTER (WHERE rig IS NOT NULL) AS initial_rig,
                   min(ended) FILTER (WHERE activity = 'DSI') AS suspension_date
            FROM reports GROUP BY api
        ), later AS (
            SELECT r.api, r.started AS resumed_date, r.rig AS resumed_rig
            FROM reports r JOIN stages s USING (api)
            WHERE r.activity IN ('DRL','ST') AND r.started > s.suspension_date
            QUALIFY row_number() OVER (PARTITION BY api ORDER BY started, ended, war_id) = 1
        ), strings AS (
            SELECT SN_WAR_FK AS war_id, SN_WAR_CSNG_INTV AS section_id,
                   CASING_SIZE AS diameter_in, CSNG_INTV_TYPE_CD AS string_type,
                   count(*) OVER (PARTITION BY SN_WAR_FK, SN_WAR_CSNG_INTV) AS specs
            FROM read_parquet('{wells._dataset("df_mv_war_tubular_summaries.parquet")}')
            SEMI JOIN reports r ON SN_WAR_FK = r.war_id
            -- A grade change can repeat one diameter in the same casing interval.
            GROUP BY SN_WAR_FK, SN_WAR_CSNG_INTV, CASING_SIZE, CSNG_INTV_TYPE_CD
        ), snapshot AS (
            SELECT r.* FROM reports r
            SEMI JOIN strings t ON r.war_id = t.war_id AND t.diameter_in > 0 AND t.string_type IN ('C','L')
            QUALIFY row_number() OVER (
                PARTITION BY api ORDER BY (activity = 'DSI') DESC, ended, war_id
            ) = 1
        ), depths AS (
            SELECT SN_WAR_FK AS war_id, SN_WAR_CSNG_INTV_FK AS section_id,
                   count(DISTINCT CSNG_SETTING_BOTM_MD) AS depth_count, min(CSNG_SETTING_BOTM_MD) AS bottom_ft
            FROM read_parquet('{wells._dataset("df_mv_war_tubular_summaries_prop.parquet")}')
            SEMI JOIN snapshot r ON SN_WAR_FK = r.war_id
            GROUP BY 1, 2
        ), inventory AS (
            SELECT t.war_id,
                   list(struct_pack(
                       diameter_in := t.diameter_in, string_type := t.string_type,
                       shoe_md_ft := CASE WHEN t.specs = 1 AND d.depth_count = 1 AND d.bottom_ft > 0
                                          THEN d.bottom_ft END
                   ) ORDER BY t.diameter_in DESC, t.section_id, t.string_type) AS casing
            FROM strings t LEFT JOIN depths d USING (war_id, section_id)
            WHERE t.diameter_in > 0 AND t.string_type IN ('C','L')
            GROUP BY t.war_id
        ), completions AS (
            SELECT s.api, min(c.COMPLETION_DATE::DATE) AS completion_date
            FROM selected s JOIN read_parquet('{wells._dataset("df_api_well_completions.parquet")}') c
              ON c.API_WELL_NUMBER = s.api
            WHERE s.spud_date IS NULL OR c.COMPLETION_DATE::DATE >= s.spud_date
            GROUP BY s.api
        )
        SELECT s.*, g.initial_rig, g.suspension_date, l.resumed_date, l.resumed_rig,
               c.completion_date, r.war_id, r.ended AS casing_date, r.activity AS casing_activity,
               r.md_ft AS reported_md_ft, coalesce(i.casing, []) AS casing
        FROM selected s
        LEFT JOIN stages g USING (api)
        LEFT JOIN later l USING (api)
        LEFT JOIN completions c USING (api)
        LEFT JOIN snapshot r USING (api)
        LEFT JOIN inventory i ON i.war_id = r.war_id
        ORDER BY s.field_code, s.spud_date, s.api
        """,
        [fields, apis],
    )


def field_development(
    wells: Sources,
    fields: list[str],
    apis: list[str],
    through: date | None,
    months: int,
) -> dict[str, Any]:
    milestones = _milestones(wells, fields, apis)
    if {row["api"] for row in milestones} != set(apis):
        raise ValueError("Some wells are outside the selected fields.")

    production = wells._dataset("df_gom_production.parquet")
    latest = wells._rows(
        f"""SELECT date_trunc('month', max("Production Date"))::DATE AS month
            FROM read_parquet('{production}')"""
    )[0]["month"]
    end = through.replace(day=1).isoformat() if through else latest
    # Keep the entire reported field as the denominator, even for a one-well selection.
    totals = wells._rows(
        f"""
        WITH records AS (
            SELECT trim("Field Name Code") AS field_code, "Api Well Number" AS api,
                   "Production Date"::DATE AS month, "Monthly Oil Volume" AS oil,
                   "Monthly Gas Volume" AS gas,
                   month BETWEEN ?::DATE - to_months(? - 1) AND ?::DATE AS in_period
            FROM read_parquet('{production}')
            WHERE trim("Field Name Code") IN (SELECT unnest(?::VARCHAR[]))
        )
        SELECT field_code, api, grouping(api) AS is_field,
               min(month) FILTER (WHERE oil > 0 OR gas > 0) AS first_production,
               min(month) FILTER (WHERE oil > 0) AS first_oil,
               count(DISTINCT month) FILTER (WHERE in_period) AS reported_months,
               CASE WHEN count_if(in_period AND oil IS NULL) = 0
                    THEN sum(oil) FILTER (WHERE in_period) END AS oil_bbl,
               CASE WHEN count_if(in_period AND gas IS NULL) = 0
                    THEN sum(gas) FILTER (WHERE in_period) END AS gas_mcf
        FROM records GROUP BY GROUPING SETS ((field_code, api), (field_code))
        HAVING grouping(api) = 1 OR api IN (SELECT unnest(?::VARCHAR[]))
        ORDER BY field_code, api
        """,
        [end, months, end, fields, apis],
    )
    field_totals = []
    by_well = {}
    for total in totals:
        if total.pop("is_field"):
            field_totals.append(total)
        else:
            by_well[total["field_code"], total["api"]] = total
    for row in milestones:
        row["production"] = by_well.get((row["field_code"], row["api"]))
    return {
        "wells": milestones,
        "fields": field_totals,
        "through": end,
        "months": months,
        "latest_month": latest,
    }
