"""DuckDB selections used by the Gulf engineering repository."""

from well_research_production_queries import MONTHLY_VOLUME_SUMS


BOREHOLES = """
    SELECT b.API_WELL_NUMBER AS api,
        CASE WHEN count(DISTINCT nullif(trim(COMPANY_NAME), '')) = 1 THEN min(nullif(trim(COMPANY_NAME), '')) END AS operator,
        CASE WHEN count(DISTINCT nullif(trim(BOREHOLE_STAT_CD), '')) = 1 THEN min(nullif(trim(BOREHOLE_STAT_CD), '')) END AS reported_status,
        CASE WHEN count(DISTINCT try_cast(BOREHOLE_STAT_DT AS DATE)) = 1 THEN min(try_cast(BOREHOLE_STAT_DT AS DATE)) END AS reported_status_date,
        CASE WHEN count(DISTINCT nullif(trim(UNDWTR_COMP_STUB), '')) = 1 THEN min(nullif(trim(UNDWTR_COMP_STUB), '')) END AS subsea_completion_type,
        CASE WHEN count(DISTINCT BH_TOTAL_MD) = 1 AND min(BH_TOTAL_MD) > 0 THEN min(BH_TOTAL_MD) END AS total_md_ft,
        CASE WHEN count(DISTINCT WELL_BORE_TVD) = 1 AND min(WELL_BORE_TVD) > 0 THEN min(WELL_BORE_TVD) END AS tvd_ft,
        CASE WHEN count(DISTINCT WATER_DEPTH) = 1 THEN min(WATER_DEPTH) END AS reported_water_depth_ft
    FROM df_boreholes b JOIN selected k ON k.api = b.API_WELL_NUMBER
    WHERE b.REGION_CODE = 'G'
    GROUP BY b.API_WELL_NUMBER
"""

PRODUCTION = f"""
    WITH monthly AS (
        SELECT k.api, date_trunc('month', p."Production Date")::DATE AS month, {MONTHLY_VOLUME_SUMS},
            CASE WHEN count("Injection Volume") = count(*)
                THEN bool_or("Injection Volume" <> 0) END AS has_injection
        FROM df_gom_production p JOIN selected k ON k.api = trim(p."Api Well Number")
        WHERE p."Production Date" < getvariable('cutoff') + INTERVAL 1 DAY
        GROUP BY k.api, month
    ), observations AS (
        SELECT *, oil_bbl IS NOT NULL AND gas_mcf IS NOT NULL AND water_bbl IS NOT NULL
                AND has_injection IS NOT NULL AS complete_activity,
            oil_bbl = 0 AND gas_mcf = 0 AND water_bbl = 0 AND NOT has_injection AS zero_activity
        FROM monthly
    ), ranked_zeros AS (
        SELECT api, month, row_number() OVER (PARTITION BY api ORDER BY month DESC) - 1 AS zero_rank
        FROM observations WHERE zero_activity
    ), streak AS (
        SELECT api, count(*) AS zero_streak FROM ranked_zeros
        WHERE date_diff('month', month, getvariable('month')) = zero_rank GROUP BY api
    )
    SELECT o.api,
        max(oil_bbl) FILTER (WHERE month = getvariable('month')) AS monthly_oil_bbl,
        max(gas_mcf) FILTER (WHERE month = getvariable('month')) AS monthly_gas_mcf,
        sum(oil_bbl)::BIGINT AS cumulative_oil_bbl,
        sum(gas_mcf)::BIGINT AS cumulative_gas_mcf,
        strftime(max(month), '%Y-%m') AS last_reported_month,
        strftime(max(month) FILTER (WHERE oil_bbl > 0 OR gas_mcf > 0), '%Y-%m') AS last_producing_month,
        date_diff('month', max(month) FILTER (WHERE oil_bbl > 0 OR gas_mcf > 0), getvariable('month'))
            AS months_since_last_production,
        count(*) AS reported_production_months,
        date_diff('month', min(month), getvariable('month')) + 1 - count(*) AS missing_production_months,
        count(*) FILTER (WHERE oil_bbl IS NULL OR gas_mcf IS NULL) AS incomplete_production_months,
        CASE WHEN monthly_oil_bbl > 0 OR monthly_gas_mcf > 0 THEN 'producing'
            WHEN monthly_oil_bbl = 0 AND monthly_gas_mcf = 0 THEN 'inactive'
            ELSE 'unknown' END AS production_status,
        CASE WHEN NOT bool_or(month = getvariable('month')) THEN 'unreported'
            WHEN monthly_oil_bbl IS NULL OR monthly_gas_mcf IS NULL THEN 'incomplete'
            ELSE 'reported' END AS monthly_coverage,
        CASE WHEN missing_production_months > 0 OR incomplete_production_months > 0 THEN 'partial'
            ELSE 'reported' END AS production_coverage,
        CASE WHEN NOT bool_or(month = getvariable('month')) THEN 'unreported'
            WHEN NOT coalesce(bool_or(complete_activity) FILTER (WHERE month = getvariable('month')), false)
                THEN 'incomplete'
            ELSE 'reported' END AS zero_activity_status,
        CASE WHEN zero_activity_status = 'reported' THEN coalesce(max(z.zero_streak), 0) END AS zero_activity_months
    FROM observations o LEFT JOIN streak z USING (api)
    GROUP BY o.api
"""

SURVEY = """
    SELECT k.api,
        max(calc_max_inclination_deg) FILTER (WHERE calc_max_inclination_deg BETWEEN 0 AND 180)
            AS max_inclination_deg,
        max(calc_max_horizontal_departure_ft) FILTER
            (WHERE isfinite(calc_max_horizontal_departure_ft) AND calc_max_horizontal_departure_ft >= 0)
            * 0.3048 AS horizontal_displacement_m,
        string_agg(DISTINCT metric_status, '; ' ORDER BY metric_status) AS survey_metric_status
    FROM df_wellpath_metrics m JOIN selected k ON k.api = m."API Number" GROUP BY k.api
"""

CASING = """
    SELECT k.api,
        list(DISTINCT c.CASING_SIZE ORDER BY c.CASING_SIZE) AS casing_diameters_in,
        max(c.CASING_SIZE) AS max_casing_diameter_in
    FROM df_WAR_main w JOIN selected k ON k.api = w.API_WELL_NUMBER
    JOIN df_mv_war_tubular_summaries c ON c.SN_WAR_FK = w.SN_WAR
    WHERE c.CSNG_INTV_TYPE_CD IN ('C','L') AND isfinite(c.CASING_SIZE) AND c.CASING_SIZE > 0
        AND coalesce(w.WAR_END_DT, w.WAR_START_DT)::DATE <= getvariable('cutoff')
    GROUP BY k.api
"""

OPERATIONS = """
    WITH activity AS (
        SELECT k.api, w.SN_WAR AS source_id, nullif(upper(trim(p.WELL_ACTIVITY_CD)), '') AS activity_code,
            coalesce(bsee_date(p.WELL_ACTV_END_DT), bsee_date(p.WELL_ACTV_START_DT),
                try_cast(w.WAR_END_DT AS DATE), try_cast(w.WAR_START_DT AS DATE)) AS activity_date
        FROM df_WAR_main w JOIN selected k ON k.api = w.API_WELL_NUMBER
        JOIN raw_war_main_prop p ON trim(p.SN_WAR) = w.SN_WAR
        WHERE w.date_sequence_valid
    ), latest AS (
        SELECT api, max(activity_date) AS latest_operation_date,
            count(DISTINCT source_id) FILTER (WHERE activity_code = 'WO') AS workover_count
        FROM activity
        WHERE activity_date <= getvariable('cutoff') AND activity_code IS NOT NULL GROUP BY api
    )
    SELECT l.api, l.latest_operation_date, l.workover_count,
        CASE WHEN count(DISTINCT a.activity_code) = 1 THEN min(a.activity_code) END AS latest_operation_type,
        CASE WHEN count(DISTINCT a.source_id) = 1 THEN min(a.source_id) END AS latest_operation_source_id,
        CASE WHEN count(DISTINCT a.activity_code) = 1 THEN 'reported' ELSE 'conflict' END AS latest_operation_status
    FROM latest l JOIN activity a ON a.api = l.api AND a.activity_date = l.latest_operation_date
        AND a.activity_code IS NOT NULL
    GROUP BY ALL
"""

BHP = """
    WITH readings AS (
        SELECT k.api, try_cast(BHTST_DATE AS DATE) AS test_date,
            -- Zero and the 999 placeholder are retained in the original survey table.
            CASE WHEN BHTST_TEMP > 0 AND BHTST_TEMP < 999 THEN BHTST_TEMP END AS temperature_f,
            CASE WHEN isfinite(BHTST_PRESSURE) AND BHTST_PRESSURE > 0 THEN BHTST_PRESSURE END AS pressure_psi,
            CASE WHEN isfinite(BHTST_TVD) AND BHTST_TVD > 0 THEN BHTST_TVD END AS tvd_ft,
            CASE WHEN isfinite(BHTST_MD) AND BHTST_MD > 0 THEN BHTST_MD END AS md_ft,
            nullif(trim(LEASE_NUMBER), '') AS lease,
            nullif(trim(COMPLETION_NAME), '') AS completion,
            nullif(trim(RESERVOIR_NAME), '') AS reservoir
        FROM df_bhp_survey s JOIN selected k ON k.api = s.API_WELL_NUMBER
        WHERE try_cast(BHTST_DATE AS DATE) <= getvariable('cutoff')
    ), t AS (
        SELECT api, test_date, temperature_f FROM readings WHERE temperature_f IS NOT NULL
        QUALIFY dense_rank() OVER (PARTITION BY api ORDER BY test_date DESC) = 1
    ), latest_pressure AS (
        SELECT * FROM readings WHERE pressure_psi IS NOT NULL
        QUALIFY dense_rank() OVER (PARTITION BY api ORDER BY test_date DESC) = 1
    ), pressure_depth AS (
        SELECT api, test_date, max(tvd_ft) AS deepest_tvd_ft,
            CASE WHEN count(DISTINCT (lease, completion, reservoir)) = 1
                      AND min(completion) IS NOT NULL AND min(reservoir) IS NOT NULL
                THEN max(md_ft) END AS comparable_md_ft,
            CASE WHEN deepest_tvd_ft IS NOT NULL THEN 'tvd'
                 WHEN comparable_md_ft IS NOT NULL THEN 'md' END AS depth_basis
        FROM latest_pressure GROUP BY api, test_date
    ), p AS (
        SELECT d.api, d.test_date, d.depth_basis,
            CASE d.depth_basis WHEN 'tvd' THEN d.deepest_tvd_ft WHEN 'md' THEN d.comparable_md_ft END AS depth_ft,
            p.pressure_psi
        FROM pressure_depth d
        LEFT JOIN latest_pressure p ON p.api = d.api AND p.test_date = d.test_date
            AND ((d.depth_basis = 'tvd' AND p.tvd_ft = d.deepest_tvd_ft)
                 OR (d.depth_basis = 'md' AND p.md_ft = d.comparable_md_ft))
    ), temp AS (
        SELECT api, test_date AS temperature_test_date,
            CASE WHEN count(DISTINCT temperature_f) = 1 THEN min(temperature_f) END AS temperature_f,
            CASE WHEN count(DISTINCT temperature_f) = 1 THEN 'reported' ELSE 'conflict' END AS temperature_status
        FROM t GROUP BY api, test_date
    ), pressure AS (
        SELECT api, test_date AS pressure_test_date, depth_ft AS pressure_test_depth_ft,
            depth_basis AS pressure_test_depth_basis,
            CASE WHEN depth_basis = 'tvd' THEN depth_ft END AS pressure_test_tvd_ft,
            CASE WHEN depth_basis = 'md' THEN depth_ft END AS pressure_test_md_ft,
            CASE WHEN count(DISTINCT pressure_psi) = 1 THEN min(pressure_psi) END AS pressure_psi,
            CASE WHEN depth_basis IS NULL THEN 'depth_unavailable'
                 WHEN count(DISTINCT pressure_psi) = 1 THEN 'reported'
                 ELSE 'conflict' END AS pressure_status
        FROM p GROUP BY api, test_date, depth_basis, depth_ft
    )
    SELECT api, temp.* EXCLUDE (api), pressure.* EXCLUDE (api)
    FROM temp FULL JOIN pressure USING (api)
"""

APM_ANSWERS = """
    SELECT DISTINCT a.api_well_number AS api,
        a.application_id AS source_id, q.SN_APM_QA AS source_row_id,
        try_cast(a.submitted_date AS DATE) AS submitted_date,
        try_cast(a.application_status_date AS DATE) AS application_status_date,
        coalesce(try_cast(a.submitted_date AS DATE), try_cast(a.application_status_date AS DATE)) AS evidence_date,
        CASE WHEN try_cast(a.submitted_date AS DATE) IS NOT NULL THEN 'apm_submitted'
             WHEN try_cast(a.application_status_date AS DATE) IS NOT NULL THEN 'apm_status' END AS date_basis,
        q.QUESTION AS question, r.RESPONSECODE AS response_code, r.QA_RESPONSE_TXT AS evidence_text,
        CASE WHEN upper(trim(r.RESPONSECODE)) IN ('YES','NO') THEN lower(trim(r.RESPONSECODE))
            WHEN nullif(trim(r.RESPONSECODE), '') IS NULL
                AND upper(trim(r.QA_RESPONSE_TXT)) IN ('YES','NO') THEN lower(trim(r.QA_RESPONSE_TXT))
        END AS answer
    FROM df_apm_applications a JOIN selected k ON k.api = a.api_well_number
    JOIN df_apm_questions q ON q.SN_APM_FK = a.application_id
    LEFT JOIN df_apm_question_responses r ON r.SN_APM_QA = q.SN_APM_QA
    WHERE regexp_matches(trim(q.QUESTION), '^is h[2₂]s present in the well[?]', 'i')
"""

CHEMISTRY = """
    SELECT c.*, coalesce(c.stated_test_date, c.source_date) AS evidence_date,
        CASE WHEN c.stated_test_date IS NOT NULL THEN 'stated_test'
             WHEN c.source_date IS NOT NULL THEN 'source_report' END AS evidence_date_basis
    FROM chemistry c JOIN selected k USING (api)
    WHERE c.analyte IN ('H2S','CO2')
"""

PLANNED_WORKOVERS = """
    SELECT w.api,
        nullif(count(DISTINCT application_id) FILTER (WHERE planned_start_date <= getvariable('cutoff')), 0)
            AS workover_application_count,
        count(DISTINCT application_id) FILTER (WHERE planned_start_date IS NULL)
            AS workover_application_undated_count,
        CASE
            WHEN workover_application_undated_count = 0 THEN 'dated'
            WHEN workover_application_count IS NOT NULL THEN 'partial'
            ELSE 'undated_only'
        END AS workover_application_status,
        'planned_start_date' AS workover_application_date_basis
    FROM workovers w JOIN selected s USING (api)
    WHERE planned_start_date <= getvariable('cutoff')
        OR (planned_start_date IS NULL AND (submitted_date IS NULL OR submitted_date <= getvariable('cutoff')))
    GROUP BY w.api
"""

COSTS = """
    SELECT DISTINCT c.API_WELL_NUMBER AS api, c.EFFECTIVE_DATE::DATE AS evidence_date,
        c.EFFECTIVE_DATE AS effective_timestamp,
        c.WELL_INST_DCOM_P50 AS p50, c.WELL_INST_DCOM_P70 AS p70,
        c.WELL_INST_DCOM_P90 AS p90, c.WELL_INST_DCOM_INDTR AS deterministic,
        c.BOREHOLE_STAT_CD AS estimate_borehole_status,
        c.BOTM_LEASE_NUM AS bottom_lease_number, c.SURF_LEASE_NUM AS surface_lease_number
    FROM df_mv_decom_cost_spud_well c JOIN selected k ON k.api = c.API_WELL_NUMBER
"""
