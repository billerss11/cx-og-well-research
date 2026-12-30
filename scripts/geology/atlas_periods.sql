CREATE TEMP TABLE atlas_period AS
WITH local AS (
    SELECT api_well_number AS api, lease_number AS lease, prod_interval_cd AS pic,
           completion_date::DATE AS start_date,
           CASE WHEN count(squeezed_date)=count(*) THEN max(squeezed_date)::DATE END AS end_date,
           count(*) AS local_rows, min(source_record_id) AS first_local_id,
           string_agg(DISTINCT source_record_id, ', ' ORDER BY source_record_id) AS local_record_ids
    FROM df_api_well_completions GROUP BY ALL
), dated AS (
    SELECT api_well_number AS api, lease, interval_code AS pic, completion_date::DATE AS start_date,
           count(*) AS atlas_rows, count(DISTINCT sand_id) AS sand_candidates,
           count_if(link_status <> 'matched') AS unresolved_links, min(sand_id) AS candidate_sand_id
    FROM atlas_link WHERE edition = 2024 AND completion_date IS NOT NULL GROUP BY ALL
), undated AS (
    SELECT DISTINCT api_well_number AS api, lease, interval_code AS pic
    FROM atlas_link WHERE edition = 2024 AND completion_date IS NULL
), scored AS (
    SELECT l.*, coalesce(d.atlas_rows, 0) AS atlas_rows, coalesce(d.sand_candidates, 0) AS sand_candidates,
           d.candidate_sand_id,
           CASE WHEN l.local_rows <> 1 THEN 'multiple_completion_records'
                WHEN l.start_date IS NULL OR l.end_date < l.start_date THEN 'invalid_period'
                WHEN u.api IS NOT NULL THEN 'undated_competing_link'
                WHEN d.api IS NULL THEN 'no_dated_atlas_link'
                WHEN d.sand_candidates > 1 THEN 'multiple_sands'
                WHEN d.unresolved_links > 0 OR d.sand_candidates = 0 THEN 'unresolved_sand'
                ELSE 'matched' END AS period_status
    FROM local l LEFT JOIN dated d USING (api, lease, pic, start_date)
    LEFT JOIN undated u USING (api, lease, pic)
)
SELECT row_number() OVER (ORDER BY api, lease, pic, start_date) AS period_id, * EXCLUDE(candidate_sand_id),
       CASE WHEN period_status = 'matched' THEN candidate_sand_id END AS sand_id
FROM scored;
