-- Preserve every observed depth, including depths whose repeated source rows
-- disagree. Dropping those rows first would interpolate across a broken station.
CREATE OR REPLACE TEMP TABLE geo_velocity AS
WITH depths AS (
    SELECT API_WELL_NUMBER AS api,survey_date,subsea_depth_ft AS station_ft,
           count(*) AS stations_at_depth, count(DISTINCT one_way_time) AS distinct_times,
           list(source_row ORDER BY source_row) AS station_rows,
           CASE WHEN count(*)=count(one_way_time) AND count(DISTINCT one_way_time)=1
                     AND min(one_way_time)>=0 AND isfinite(min(one_way_time))
                     AND station_ft>=0 AND isfinite(station_ft)
                THEN min(one_way_time) END AS station_ms
    FROM df_velocity_stations GROUP BY API_WELL_NUMBER,survey_date,subsea_depth_ft
), ordered AS (
    SELECT *, max(station_ms) OVER (PARTITION BY api,survey_date ORDER BY station_ft
                                    ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prior_max_ms,
              min(station_ms) OVER (PARTITION BY api,survey_date ORDER BY station_ft
                                    ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING) AS next_min_ms
    FROM depths
)
SELECT *, CASE WHEN station_ms IS NULL THEN 'missing or conflicting station'
               WHEN station_ms<=prior_max_ms OR station_ms>=next_min_ms THEN 'non-increasing time'
               ELSE 'valid' END AS station_status
FROM ordered;

CREATE OR REPLACE TEMP TABLE geo_time_ties AS
WITH surveys AS (
    SELECT api,survey_date,min(station_ft) AS survey_start_ft,max(station_ft) AS survey_end_ft,
           countif(station_ft IS NULL OR NOT isfinite(station_ft)) AS unlocated_stations
    FROM geo_velocity GROUP BY api,survey_date
), notes AS (
    SELECT API_WELL_NUMBER AS api,survey_date,
           list(DISTINCT comment ORDER BY comment) FILTER (WHERE nullif(trim(comment),'') IS NOT NULL) AS survey_comments
    FROM df_velocity_stations GROUP BY 1,2
), targets AS (
    SELECT m.*,s.survey_date,s.survey_start_ft,s.survey_end_ft,s.unlocated_stations,
           b.RKB_ELEVATION AS borehole_rkb_ft,n.survey_comments
    FROM geo_markers m LEFT JOIN surveys s USING (api)
    LEFT JOIN notes n USING (api,survey_date)
    LEFT JOIN df_boreholes b ON m.api=b.API_WELL_NUMBER
), brackets AS (
    SELECT t.*,l.station_ft AS lower_ft,l.station_ms AS lower_ms,l.station_rows AS lower_rows,
           u.station_ft AS upper_ft,u.station_ms AS upper_ms,u.station_rows AS upper_rows,
           (u.station_ft-l.station_ft)*1000/nullif(u.station_ms-l.station_ms,0) AS interval_velocity_ft_s,
           CASE WHEN t.subsea_ft IS NULL THEN t.selection_status
                WHEN t.survey_date IS NULL THEN 'no survey for API'
                WHEN t.rkb_ft IS DISTINCT FROM t.borehole_rkb_ft THEN 'unconfirmed rig datum'
                WHEN l.station_ft IS NULL OR u.station_ft IS NULL THEN 'outside survey coverage'
                WHEN l.station_status<>'valid' THEN l.station_status
                WHEN u.station_status<>'valid' THEN u.station_status
                WHEN l.station_ft=u.station_ft THEN 'exact'
                WHEN t.unlocated_stations>0 THEN 'survey has unlocated station'
                WHEN u.station_ft-l.station_ft>1000 THEN 'station gap over 1000 ft'
                -- A conservative review band for apparent one-way interval velocity.
                WHEN interval_velocity_ft_s NOT BETWEEN 3500 AND 30000 THEN 'review interval velocity'
                ELSE 'interpolated' END AS tie_status
    FROM targets t
    ASOF LEFT JOIN geo_velocity l ON t.api=l.api AND t.survey_date=l.survey_date AND t.subsea_ft>=l.station_ft
    ASOF LEFT JOIN geo_velocity u ON t.api=u.api AND t.survey_date=u.survey_date AND t.subsea_ft<=u.station_ft
)
SELECT *, CASE WHEN tie_status='exact' THEN lower_ms
               WHEN tie_status='interpolated' THEN
                    lower_ms+(subsea_ft-lower_ft)*(upper_ms-lower_ms)/(upper_ft-lower_ft)
          END AS one_way_ms
FROM brackets;
