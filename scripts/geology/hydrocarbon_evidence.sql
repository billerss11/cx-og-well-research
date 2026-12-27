CREATE TEMP TABLE ihl AS
SELECT SALE AS sale, SOURCE_TABLE AS source_table, SOURCE_ROW AS source_row,
       API_WELL_NUMBER AS api, API_WELL_N AS source_api, CLASSIFICATION AS classification,
       INTERVAL_TYPE AS interval_type, LEASE_NUMB AS lease, TOP_MD_FT AS ihl_top_md_ft,
       BASE_MD_FT AS ihl_base_md_ft,
       CASE WHEN INTERVAL_TYPE='pay' THEN FLUID_CODE END AS ihl_fluid_code,
       CASE WHEN INTERVAL_TYPE='produced_perforation' THEN FLUID_CODE END AS produced_product_code,
       SAND_NAME AS ihl_sand,
       DUPLICATE_SOURCE_RECORD AS duplicate_source_record, INTERVAL_ISSUE AS ihl_issue
FROM df_ihl_intervals;

CREATE TEMP TABLE eor_intervals AS
SELECT h.API_WELL_NUMBER AS api, i.SN_EOR_FK AS eor_id, i.SN_HC_BEARING_INTVL AS eor_interval_id,
       i.INTERVAL_NAME AS eor_interval_name, i.TOP_MD AS eor_top_md_ft, i.BOTTOM_MD AS eor_base_md_ft,
       i.HYDROCARBON_TYPE_CD AS eor_fluid_code, c.VALUE_DESC AS eor_fluid_description,
       coalesce(i.TOP_MD > 0 AND i.BOTTOM_MD > i.TOP_MD, false) AS valid_eor_md,
       count(*) AS source_records
FROM df_eor_mv_hcbearing_intervals i
JOIN df_eor_mv_eor_mainquery h ON i.SN_EOR_FK = h.SN_EOR
LEFT JOIN df_eor_mv_eor_hydrobarbtypecodes c ON c.VALUE = i.HYDROCARBON_TYPE_CD
SEMI JOIN ihl ON h.API_WELL_NUMBER = ihl.api
GROUP BY ALL;

CREATE TEMP TABLE hydrocarbon_comparison AS
WITH coverage AS (
    SELECT api, sum(source_records) AS eor_records,
           sum(source_records) FILTER (WHERE valid_eor_md) AS valid_eor_records
    FROM eor_intervals GROUP BY api
)
SELECT i.*, e.* EXCLUDE(api, valid_eor_md),
       CASE WHEN i.api IS NOT NULL THEN coalesce(c.eor_records, 0) END AS eor_records_at_api,
       CASE WHEN i.api IS NOT NULL THEN coalesce(c.valid_eor_records, 0) END AS valid_eor_records_at_api,
       count(e.eor_id) OVER (PARTITION BY i.sale, i.source_table, i.source_row) AS overlapping_eor_intervals,
       CASE WHEN e.eor_id IS NOT NULL THEN greatest(i.ihl_top_md_ft, e.eor_top_md_ft) END AS overlap_top_md_ft,
       CASE WHEN e.eor_id IS NOT NULL THEN least(i.ihl_base_md_ft, e.eor_base_md_ft) END AS overlap_base_md_ft,
       overlap_base_md_ft - overlap_top_md_ft AS overlap_ft,
       CASE
           WHEN i.ihl_issue IS NOT NULL THEN i.ihl_issue
           WHEN c.api IS NULL THEN 'no_eor_interval_at_api'
           WHEN c.valid_eor_records IS NULL THEN 'no_valid_eor_interval_at_api'
           WHEN e.eor_id IS NULL THEN 'no_positive_overlap'
           WHEN i.interval_type='produced_perforation' THEN
               CASE WHEN i.produced_product_code IS NULL OR e.eor_fluid_code IS NULL THEN 'missing_product_or_fluid'
                    WHEN i.produced_product_code=e.eor_fluid_code THEN 'produced_product_code_matches'
                    ELSE 'produced_product_code_differs' END
           WHEN i.ihl_fluid_code IS NULL OR e.eor_fluid_code IS NULL THEN 'missing_fluid'
           WHEN i.ihl_fluid_code = e.eor_fluid_code THEN 'same_fluid_code'
           WHEN e.eor_fluid_code='B' AND i.ihl_fluid_code IN ('O','G') THEN 'shared_fluid_component'
           WHEN (i.ihl_fluid_code, e.eor_fluid_code) IN (('G','O'), ('O','G')) THEN 'oil_gas_disagreement'
           ELSE 'different_fluid_codes'
       END AS comparison_status
FROM ihl i LEFT JOIN coverage c USING (api)
LEFT JOIN eor_intervals e ON e.api = i.api AND i.ihl_issue IS NULL AND e.valid_eor_md
    AND i.ihl_top_md_ft < e.eor_base_md_ft AND e.eor_top_md_ft < i.ihl_base_md_ft;

-- Retain the logging-run grain separately so additional runs cannot multiply interval counts.
CREATE TEMP TABLE hydrocarbon_logs AS
WITH runs AS (
    SELECT w.API_WELL_NUMBER AS api, r.SN_WAR_FK AS war_id, r.SN_OPEN_HOLE AS run_id,
           r.TOOL_LOGGING_METHOD_NAME AS method, r.OPERATIONS_COMPLETED_DATE AS run_date,
           r.LOG_INTV_TOP_MD AS run_top_md_ft, r.LOG_INTV_BOTM_MD AS run_base_md_ft
    FROM df_open_hole_runs r JOIN df_WAR_main w ON r.SN_WAR_FK = w.SN_WAR
    WHERE r.LOG_INTV_TOP_MD >= 0 AND r.LOG_INTV_BOTM_MD > r.LOG_INTV_TOP_MD
)
SELECT c.sale, c.source_table, c.source_row, c.api, c.interval_type, c.ihl_top_md_ft, c.ihl_base_md_ft,
       c.eor_id, c.eor_interval_id, c.eor_top_md_ft, c.eor_base_md_ft,
       r.* EXCLUDE(api),
       least(r.run_base_md_ft, c.ihl_base_md_ft) - greatest(r.run_top_md_ft, c.ihl_top_md_ft)
           AS logged_ihl_md_ft,
       CASE WHEN c.eor_id IS NOT NULL THEN greatest(0, least(r.run_base_md_ft, c.overlap_base_md_ft)
           - greatest(r.run_top_md_ft, c.overlap_top_md_ft)) END AS logged_common_md_ft
FROM hydrocarbon_comparison c JOIN runs r ON c.api = r.api AND c.ihl_issue IS NULL
    AND r.run_top_md_ft < c.ihl_base_md_ft AND c.ihl_top_md_ft < r.run_base_md_ft;
