CREATE OR REPLACE TEMP VIEW geo_observations AS
SELECT p.API_WELL_NUMBER AS api, p.* EXCLUDE (API_WELL_NUMBER),
       h.report_date, h.release_date, h.rkb_ft, h.water_depth_ft, h.ecozone_equivalent,
       h.first_sample_ft, h.high_sample_ft, h.low_sample_ft, h.source_remarks,
       h.source_file AS header_file, h.source_row AS header_row,
       CASE WHEN p.tvd_ft > 0 AND p.md_ft >= p.tvd_ft AND h.rkb_ft > 0
            THEN p.tvd_ft - h.rkb_ft END AS subsea_ft,
       CASE WHEN p.event IS NULL OR p.event = '- - - - -' THEN 'unnamed observation'
            WHEN lower(p.event) IN ('first sample examined','last sample examined') THEN 'sampling limit'
            WHEN lower(p.event) IN ('poor sample interval top','poor sample interval bottom',
                 'sample gap top','sample gap bottom','reworked material','jumbled (mixed) zone',
                 'normal section') THEN 'sample or section condition' END AS sample_context
FROM df_paleo_picks p
JOIN df_paleo_reports h USING (API_WELL_NUMBER, report_id);

-- Retain invalid and competing records in coverage. One flagged choice supersedes auto-selection.
CREATE OR REPLACE TEMP TABLE geo_markers AS
WITH candidates AS (
    SELECT o.*, m.report_id AS requested_report_id, m.source_row AS requested_source_row,
           CASE WHEN m.report_id IS NULL THEN confidence = 'DEF' AND at_in = 'AT'
                ELSE o.report_id = m.report_id AND (m.source_row IS NULL OR m.source_row=o.source_row)
           END AS candidate
    FROM geo_observations o LEFT JOIN geo_manual m USING (api,event)
), summary AS (
    SELECT api,event,requested_report_id,requested_source_row, sample_context,
           count(*) AS observation_count, countif(candidate) AS candidate_count,
           countif(candidate AND subsea_ft IS NULL) AS invalid_count,
           countif(candidate AND subsea_ft<greatest(water_depth_ft,0)) AS above_mudline,
           countif(candidate AND at_in IS DISTINCT FROM 'AT') AS within_or_unknown,
           count(DISTINCT (md_ft,tvd_ft,rkb_ft)) FILTER (WHERE candidate AND subsea_ft IS NOT NULL) AS distinct_depths,
           list(DISTINCT report_id ORDER BY report_id) FILTER (WHERE candidate) AS report_ids,
           list(source_row ORDER BY source_row) FILTER (WHERE candidate) AS source_rows,
           min(md_ft) FILTER (WHERE candidate) AS candidate_md,
           min(tvd_ft) FILTER (WHERE candidate) AS candidate_tvd,
           min(rkb_ft) FILTER (WHERE candidate) AS candidate_rkb
    FROM candidates GROUP BY ALL
), classified AS (
    SELECT *, CASE
        WHEN sample_context IS NOT NULL THEN sample_context
        WHEN requested_report_id IS NOT NULL AND candidate_count=0 THEN 'manual selection not found'
        WHEN requested_report_id IS NOT NULL AND candidate_count>1 THEN 'manual selection requires observation row'
        WHEN within_or_unknown>0 THEN 'manual observation outside event top'
        WHEN candidate_count=0 THEN 'no definite top'
        WHEN invalid_count>0 THEN 'missing or invalid depth or datum'
        WHEN above_mudline>0 THEN 'above reported mudline'
        WHEN distinct_depths<>1 THEN 'competing depths or datums'
        WHEN requested_report_id IS NOT NULL THEN 'manual'
        ELSE 'automatic' END AS selection_status
    FROM summary
)
SELECT * EXCLUDE (candidate_md,candidate_tvd,candidate_rkb,within_or_unknown,invalid_count),
       CASE WHEN selection_status IN ('manual','automatic') THEN candidate_md END AS md_ft,
       CASE WHEN selection_status IN ('manual','automatic') THEN candidate_tvd END AS tvd_ft,
       CASE WHEN selection_status IN ('manual','automatic') THEN candidate_rkb END AS rkb_ft,
       CASE WHEN selection_status IN ('manual','automatic') THEN candidate_tvd-candidate_rkb END AS subsea_ft
FROM classified;
