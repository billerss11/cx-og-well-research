WITH reports AS (
    SELECT "Api Well Number" AS api, nullif(trim("Lease Number"), '') AS lease,
           nullif(trim("Production Interval Code"), '') AS pic,
           date_trunc('month', "Production Date")::DATE AS month,
           nullif(trim("Completion Name"), '') AS well_name,
           CASE WHEN length(trim("Well Status Code")) = 1 THEN '0' || trim("Well Status Code")
                ELSE nullif(trim("Well Status Code"), '') END AS status_code,
           nullif(trim("Product Code"), '') AS product_code, "Injection Volume" AS reported_injection_volume,
           "Monthly Oil Volume" AS reported_oil_bbl, "Monthly Gas Volume" AS reported_gas_mcf,
           "Monthly Water Volume" AS reported_water_bbl,
           "Days On Prod" AS reported_days, file_row_number + 1 AS ogor_row
    FROM df_gom_production
    WHERE "Field Name Code" = getvariable('field_code')
      AND "Production Date" >= getvariable('from_month')
      AND "Production Date" < getvariable('to_month') + INTERVAL 1 MONTH
      AND "Api Well Number" IN (SELECT api FROM sand_apis)
), classified AS (
    SELECT *,
           -- ONRR MPRH Appendix H and legacy BSEE OGOR-A status codes.
           CASE WHEN status_code = '04' THEN 'injection'
                WHEN status_code = '05' THEN 'disposal'
                WHEN status_code IN ('03', '06', '07', '18', '22') THEN 'service'
                WHEN product_code IN ('O', 'G') AND (
                    status_code IN ('08', '09', '10', '11', '19', '20', '23')
                    OR (status_code IN ('12', '13')
                        AND coalesce(reported_oil_bbl, 0) = 0 AND coalesce(reported_water_bbl, 0) = 0
                        AND (reported_oil_bbl IS NOT NULL OR reported_water_bbl IS NOT NULL))
                    OR (status_code IS NULL AND (reported_oil_bbl > 0 OR reported_gas_mcf > 0)
                        AND reported_days = trunc(reported_days)
                        AND reported_days BETWEEN 1 AND day(last_day(month)))
                ) THEN 'production'
                ELSE 'other_activity' END AS activity
    FROM reports
), counted AS (
    SELECT *, count(*) OVER (PARTITION BY api, lease, pic, month, activity, product_code) AS ogor_rows
    FROM classified
)
SELECT r.*,
       day(last_day(r.month)) AS calendar_days,
       periods.overlap_days AS completion_overlap_days,
       periods.evidence AS completion_periods,
       links.evidence AS atlas_links,
       periods.sand_id AS assigned_sand_id,
       CASE WHEN periods.candidates IS NULL THEN 'no_completion_period'
            WHEN periods.candidates <> 1 THEN 'multiple_completion_records'
            WHEN periods.status <> 'matched' THEN periods.status
            WHEN periods.sand_id <> getvariable('sand_id') THEN 'other_sand'
            WHEN r.activity NOT IN ('injection', 'production') THEN r.activity
            WHEN ogor_rows <> 1 THEN 'multiple_ogor_records'
            WHEN periods.overlap_days < calendar_days AND r.reported_days > periods.overlap_days
                THEN 'days_exceed_completion_period'
            ELSE 'matched' END AS assignment,
       CASE WHEN assignment = 'matched' AND activity = 'injection' AND isfinite(reported_injection_volume)
            THEN reported_injection_volume END AS water_injection_bbl,
       CASE WHEN assignment = 'matched' AND activity = 'production' THEN reported_oil_bbl END AS oil_bbl,
       CASE WHEN assignment = 'matched' AND activity = 'production' AND isfinite(reported_water_bbl)
            THEN reported_water_bbl END AS produced_water_bbl,
       CASE WHEN assignment = 'matched'
                 AND reported_days = trunc(reported_days)
                 AND reported_days BETWEEN 1 AND periods.overlap_days
            THEN reported_days::INTEGER END AS rate_denominator_days
FROM counted r
LEFT JOIN LATERAL (
    SELECT sum(p.local_rows) AS candidates, min(p.period_status) AS status,
           CASE WHEN sum(p.local_rows) = 1 THEN min(p.sand_id) END AS sand_id,
           max(least(p.end_date, last_day(r.month)) - greatest(p.start_date, r.month) + 1)
               FILTER (WHERE p.start_date IS NOT NULL) AS overlap_days,
           list(struct_pack(start_date := p.start_date, end_date := p.end_date,
                            record_ids := p.local_record_ids, record_count := p.local_rows,
                            status := p.period_status)
                ORDER BY p.start_date, p.end_date, p.period_id) AS evidence
    FROM atlas_period p
    WHERE p.api = r.api AND p.lease = r.lease AND p.pic = r.pic
      AND (p.start_date IS NULL OR p.start_date <= last_day(r.month))
      AND (p.end_date IS NULL OR p.end_date >= r.month)
) periods ON true
LEFT JOIN LATERAL (
    SELECT list(struct_pack(source_row := a.source_row, sand_id := a.sand_id,
                            field := a.field, sand := a.sand, play := a.play,
                            reservoir := a.reservoir_name, link_status := a.link_status,
                            start_date := a.completion_date::DATE)
               ORDER BY a.completion_date, a.source_row) AS evidence
    FROM atlas_link a
    WHERE a.api_well_number = r.api AND a.lease = r.lease AND a.interval_code = r.pic
) links ON true
ORDER BY r.month, r.api, r.lease, r.pic, r.ogor_row;
