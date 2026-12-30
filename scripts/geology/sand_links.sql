-- One row per Atlas cross-reference, even when a play is unresolved or sand labels collide.
CREATE TEMP TABLE atlas_link AS
WITH keys AS (
    SELECT edition, field, play_number, sand, count(*) AS sand_candidates,
           CASE WHEN count(*) = 1 THEN min(sand_id) END AS sand_id
    FROM df_sand_history GROUP BY ALL
)
SELECT x.*, k.sand_id, coalesce(k.sand_candidates, 0) AS sand_candidates,
       CASE WHEN x.api_well_number IS NULL THEN 'invalid_api'
            WHEN x.play_number IS NULL THEN 'unresolved_play'
            WHEN k.sand_id IS NULL AND k.sand_candidates > 1 THEN 'multiple_sands'
            WHEN k.sand_id IS NULL THEN 'unresolved_sand'
            ELSE 'matched' END AS link_status
FROM df_sand_completion_history x LEFT JOIN keys k USING (edition, field, play_number, sand);
