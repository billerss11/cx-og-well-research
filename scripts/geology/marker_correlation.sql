-- BSEE published points use MD and TVD in feet from the rig. A repeated MD with
-- disagreeing TVDs stays in the station sequence as an unusable bracket.
CREATE OR REPLACE TEMP TABLE geo_direction AS
SELECT p."API Number" AS api, p."Survey Point MD" AS station_md,
       CASE WHEN count(DISTINCT p."Survey Point TVD")=1 AND count(*)=count(p."Survey Point TVD")
                 AND min(p."Survey Point TVD")>=0 AND max(p."Survey Point TVD")<=station_md+1
            THEN min(p."Survey Point TVD") END AS station_tvd
FROM df_points p SEMI JOIN (SELECT DISTINCT api FROM geo_markers WHERE subsea_ft IS NOT NULL) g
ON p."API Number"=g.api
WHERE p."Survey Point MD">=0 GROUP BY p."API Number",p."Survey Point MD";

CREATE OR REPLACE TEMP TABLE geo_correlated AS
WITH boreholes AS (
    SELECT API_WELL_NUMBER AS api,
           CASE WHEN count(DISTINCT REGION_CODE)=1 AND count(*)=count(REGION_CODE) THEN min(REGION_CODE) END AS region_code,
           CASE WHEN count(DISTINCT FIELD)=1 AND count(*)=count(FIELD) THEN min(FIELD) END AS field,
           CASE WHEN count(DISTINCT RKB_ELEVATION)=1 AND count(*)=count(RKB_ELEVATION)
                THEN min(RKB_ELEVATION) END AS borehole_rkb_ft
    FROM df_boreholes GROUP BY API_WELL_NUMBER
), brackets AS (
    SELECT m.*, b.region_code,b.field,b.borehole_rkb_ft,
           l.station_md AS lower_md,l.station_tvd AS lower_tvd,
           u.station_md AS upper_md,u.station_tvd AS upper_tvd,
           CASE WHEN m.subsea_ft IS NULL THEN m.selection_status
                WHEN b.api IS NULL THEN 'missing borehole'
                WHEN b.region_code IS DISTINCT FROM 'G' THEN 'no unique Gulf borehole region'
                WHEN b.borehole_rkb_ft IS NULL OR m.rkb_ft<>b.borehole_rkb_ft THEN 'unconfirmed rig datum'
                WHEN l.station_md IS NULL OR u.station_md IS NULL THEN 'outside directional coverage'
                WHEN l.station_tvd IS NULL OR u.station_tvd IS NULL THEN 'invalid directional station'
                WHEN abs(u.station_tvd-l.station_tvd)>u.station_md-l.station_md+1 THEN 'invalid directional bracket'
                WHEN u.station_md-l.station_md>1000 THEN 'directional station gap over 1000 ft'
                ELSE 'resolved' END AS tie_status
    FROM geo_markers m LEFT JOIN boreholes b USING(api)
    ASOF LEFT JOIN geo_direction l ON m.api=l.api AND m.md_ft>=l.station_md
    ASOF LEFT JOIN geo_direction u ON m.api=u.api AND m.md_ft<=u.station_md
), checked AS (
    SELECT *, CASE WHEN tie_status='resolved' THEN
        CASE WHEN lower_md=upper_md THEN lower_tvd
             ELSE lower_tvd+(md_ft-lower_md)*(upper_tvd-lower_tvd)::DOUBLE/(upper_md-lower_md) END
        END AS survey_tvd_ft
    FROM brackets
)
SELECT *, survey_tvd_ft-tvd_ft AS survey_minus_reported_ft,
       CASE WHEN tie_status<>'resolved' THEN tie_status
            WHEN abs(survey_minus_reported_ft)>10 THEN 'survey and Paleo TVD differ by over 10 ft'
            -- Published named field codes include HI573A and EW1006. WILD
            -- and WLD-prefixed wildcat block codes do not identify fields.
            WHEN NOT coalesce(regexp_full_match(field,'[A-Z]{2}[0-9]{3,4}[A-Z]?'),false)
                THEN 'unassigned or wildcat field'
            -- A BSEE age + named stage + named taxon/qualifier is stricter
            -- than matching lithology, a sample boundary or a local abundance label.
            WHEN NOT regexp_matches(event,
                '^(Upper |Middle |Lower )?(Holocene|Pleistocene|Pliocene|Miocene|Oligocene|Eocene|Paleocene|Cretaceous|Jurassic|Triassic) \([A-Za-z]+\) [A-Z][a-z]+[?]? +[^ ]+')
                OR regexp_matches(lower(event),
                    '\b(salt|sand|limestone|shale|clay|sample|cement|material|fauna|section|formation|fault|zone)\b')
                THEN 'no named age- and stage-qualified bioevent'
            ELSE 'eligible' END AS field_pair_status
FROM checked;

-- For each field/well pair compare successive shared, resolved markers. Sort on
-- the first well so that reversals in the second well remain visible.
CREATE OR REPLACE TEMP TABLE geo_field_comparisons AS
WITH shared AS (
    SELECT a.field, a.api AS api_a,b.api AS api_b, a.event,
           a.subsea_ft AS a_subsea_ft,b.subsea_ft AS b_subsea_ft,
           a.source_rows AS a_source_rows,b.source_rows AS b_source_rows,
           a.report_ids AS a_reports,b.report_ids AS b_reports,
           a.selection_status AS a_selection,b.selection_status AS b_selection,
           count(*) OVER (PARTITION BY a.field,a.api,b.api,a.subsea_ft) AS a_markers_at_depth,
           count(*) OVER (PARTITION BY a.field,a.api,b.api,b.subsea_ft) AS b_markers_at_depth,
           row_number() OVER (PARTITION BY a.field,a.api,b.api ORDER BY b.subsea_ft,a.event) AS b_position
    FROM geo_correlated a JOIN geo_correlated b ON a.api<b.api AND a.field=b.field AND a.event=b.event
    WHERE a.field_pair_status='eligible' AND b.field_pair_status='eligible'
), ordered AS (
    SELECT *, lag(event) OVER pair AS previous_event,lag(b_position) OVER pair AS previous_b_position,
           lag(a_markers_at_depth) OVER pair AS previous_a_count,lag(b_markers_at_depth) OVER pair AS previous_b_count,
           lag(a_subsea_ft) OVER pair AS a_previous_ft,lag(b_subsea_ft) OVER pair AS b_previous_ft,
           lag(a_source_rows) OVER pair AS a_previous_rows,lag(b_source_rows) OVER pair AS b_previous_rows,
           lag(a_reports) OVER pair AS a_previous_reports,lag(b_reports) OVER pair AS b_previous_reports,
           lag(a_selection) OVER pair AS a_previous_selection,lag(b_selection) OVER pair AS b_previous_selection
    FROM shared
    WINDOW pair AS (PARTITION BY field,api_a,api_b ORDER BY a_subsea_ft,event)
)
SELECT * EXCLUDE (a_markers_at_depth,b_markers_at_depth,previous_a_count,previous_b_count,b_position,previous_b_position),
       CASE WHEN b_position=previous_b_position+1 THEN 'same successive order'
            WHEN b_position<previous_b_position THEN 'order reversed'
            ELSE 'another shared marker intervenes in second well' END AS comparison_order,
       b_subsea_ft-a_subsea_ft AS unaligned_error_ft,
       b_previous_ft-a_previous_ft AS preceding_offset_ft,
       unaligned_error_ft-preceding_offset_ft AS residual_ft
FROM ordered WHERE a_markers_at_depth=1 AND b_markers_at_depth=1 AND previous_a_count=1 AND previous_b_count=1;
