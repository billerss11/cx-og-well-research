-- Use the last pre-spud submission, even if it has no picks. An older
-- application with a more complete marker list must not silently replace it.
CREATE TEMP TABLE formation_wells AS
SELECT API_WELL_NUMBER AS api, trim(FIELD) AS field, trim(WELL_NAME) AS well,
       WELL_SPUD_DATE::DATE AS spud, TOTAL_DEPTH_DATE::DATE AS td_date,
       BH_TOTAL_MD AS td_md_ft, RKB_ELEVATION AS kb_ft, WATER_DEPTH AS water_ft
FROM df_boreholes WHERE REGION_CODE='G';

CREATE TEMP TABLE permit_timeline AS
WITH headers AS (
    SELECT DISTINCT w.api, p.SN_APD AS apd, p.APD_SUB_STATUS_DT::TIMESTAMP AS filed,
           p.APD_STATUS_DT::DATE AS status_date, p.PRP_RKB_ELEV AS planned_kb_ft,
           w.spud, w.kb_ft, w.water_ft
    FROM formation_wells w JOIN df_apd_main p ON p.API_WELL_NUMBER=w.api
), ranked AS (
    SELECT *, max(filed) FILTER (WHERE filed::DATE<spud) OVER (PARTITION BY api) AS last_pre_spud,
           max(filed) OVER (PARTITION BY api) AS last_filing,
           count(*) OVER (PARTITION BY api,filed) AS versions_at_filing
    FROM headers
)
SELECT *, filed=last_pre_spud AND versions_at_filing=1 AS pre_spud,
       filed=last_filing AND versions_at_filing=1 AS latest,
       CASE WHEN spud IS NULL OR filed IS NULL THEN 'unknown date'
            WHEN filed::DATE>=spud THEN 'on or after spud'
            WHEN filed<last_pre_spud THEN 'superseded before spud'
            WHEN versions_at_filing>1 THEN 'multiple last pre-spud submissions'
            ELSE 'last pre-spud submission' END AS timing
FROM ranked;

-- Fold only these structured labels. Numbered salt bodies retain their numbers.
CREATE TEMP MACRO marker_name(label) AS
    CASE WHEN upper(trim(label)) IN ('TOP OF SALT','TOP SALT','SALT TOP') THEN 'TOP OF SALT'
         WHEN upper(trim(label)) IN ('BASE OF SALT','BASE SALT','SALT BASE','BOTTOM OF SALT','BOTTOM SALT')
              THEN 'BASE OF SALT'
         ELSE nullif(upper(trim(label)), '') END;

CREATE TEMP TABLE formation_records AS
SELECT h.api, 'APD' AS origin, h.apd AS report_id, h.filed AS record_date, h.status_date,
       g.GEO_MARKER_NAME AS source_label, marker_name(g.GEO_MARKER_NAME) AS marker,
       g.TOP_MD AS md_ft, h.planned_kb_ft AS source_kb_ft,
       h.timing, h.pre_spud, h.latest,
       CASE WHEN g.TOP_MD IS NULL OR g.TOP_MD<=0 THEN 'invalid MD'
            WHEN h.water_ft>0 AND g.TOP_MD<h.planned_kb_ft+h.water_ft THEN 'above reported mudline'
            WHEN h.kb_ft IS NULL OR h.kb_ft<=0 OR h.planned_kb_ft IS DISTINCT FROM h.kb_ft
                 THEN 'unverified APD datum' END AS issue
FROM permit_timeline h JOIN df_apd_geologic g ON h.apd=g.SN_APD
UNION ALL
SELECT w.api, 'EOR', e.SN_EOR, e.BOREHOLE_STAT_DT::DATE, e.BOREHOLE_STAT_DT::DATE,
       g.GEO_MARKER_NAME, marker_name(g.GEO_MARKER_NAME), g.TOP_MD, w.kb_ft,
       'borehole status date', false, false,
       CASE WHEN w.td_date IS NULL OR e.BOREHOLE_STAT_DT IS NULL OR e.BOREHOLE_STAT_DT::DATE<w.td_date
                 THEN 'no post-TD status'
            WHEN w.kb_ft IS NULL OR w.kb_ft<=0 THEN 'missing borehole datum'
            WHEN w.water_ft>0 AND g.TOP_MD<w.kb_ft+w.water_ft THEN 'above reported mudline'
            WHEN g.TOP_MD IS NULL OR g.TOP_MD<=0 OR w.td_md_ft IS NULL OR g.TOP_MD>w.td_md_ft
                 THEN 'invalid MD' END
FROM formation_wells w JOIN df_eor_mv_eor_mainquery e ON e.API_WELL_NUMBER=w.api
JOIN df_eor_mv_eor_geomarkers g ON e.SN_EOR=g.SN_EOR_FK;

CREATE TEMP TABLE formation_comparison AS
WITH grouped AS (
    SELECT api, marker,
           list(DISTINCT report_id ORDER BY report_id) FILTER (WHERE pre_spud) AS apd_ids,
           list(DISTINCT report_id ORDER BY report_id) FILTER (WHERE latest) AS latest_ids,
           list(DISTINCT report_id ORDER BY report_id) FILTER (WHERE origin='EOR' AND issue IS NULL) AS eor_ids,
           count(DISTINCT md_ft) FILTER (WHERE pre_spud AND issue IS NULL) AS plan_count,
           count(DISTINCT md_ft) FILTER (WHERE origin='EOR' AND issue IS NULL) AS eor_count,
           CASE WHEN plan_count=1 THEN min(md_ft) FILTER (WHERE pre_spud AND issue IS NULL) END AS plan_md_ft,
           CASE WHEN eor_count=1 THEN min(md_ft) FILTER (WHERE origin='EOR' AND issue IS NULL) END AS eor_md_ft,
           CASE WHEN count(DISTINCT md_ft) FILTER (WHERE latest AND issue IS NULL)=1
                THEN min(md_ft) FILTER (WHERE latest AND issue IS NULL) END AS latest_md_ft
    FROM formation_records WHERE marker IS NOT NULL GROUP BY api,marker
)
SELECT w.field,w.well,w.spud,w.td_date,g.*, eor_md_ft-plan_md_ft AS shift_ft,
       eor_md_ft-latest_md_ft AS latest_shift_ft,
       CASE WHEN plan_count>1 OR eor_count>1 THEN 'competing marker depths'
            WHEN plan_md_ft IS NULL THEN 'no usable pre-spud pick'
            WHEN eor_md_ft IS NULL THEN 'no usable EOR pick'
            ELSE 'paired' END AS comparison_status
FROM grouped g JOIN formation_wells w USING (api);

-- Aggregate each side of the WAR interval key before joining. A change in
-- grade can repeat one diameter without making the bottom ambiguous.
CREATE TEMP TABLE shoe_records AS
WITH specs AS (
    SELECT SN_WAR_FK AS war, SN_WAR_CSNG_INTV AS section_id,
           count(DISTINCT (CSNG_INTV_TYPE_CD,CASING_SIZE)) AS versions,
           min(CSNG_INTV_TYPE_CD) AS kind, min(CASING_SIZE) AS diameter_in
    FROM df_mv_war_tubular_summaries GROUP BY 1,2
), depths AS (
    SELECT SN_WAR_FK AS war, SN_WAR_CSNG_INTV_FK AS section_id,
           count(DISTINCT CSNG_SETTING_BOTM_MD) AS depth_count,
           bool_or(CSNG_SETTING_TOP_MD >= CSNG_SETTING_BOTM_MD OR CSNG_SETTING_TOP_MD < 0) AS invalid_top,
           list(DISTINCT CSNG_SETTING_TOP_MD ORDER BY CSNG_SETTING_TOP_MD) AS source_tops,
           list(DISTINCT CSNG_SETTING_BOTM_MD ORDER BY CSNG_SETTING_BOTM_MD) AS source_depths,
           list(DISTINCT CSNG_SETTING_BOTM_MD ORDER BY CSNG_SETTING_BOTM_MD)
               FILTER (WHERE coalesce(CSNG_SETTING_TOP_MD,0)>=0 AND
                       CSNG_SETTING_BOTM_MD>coalesce(CSNG_SETTING_TOP_MD,0)) AS possible_bottoms,
           min(CSNG_SETTING_BOTM_MD) AS bottom_ft
    FROM df_mv_war_tubular_summaries_prop GROUP BY 1,2
)
SELECT w.api,r.WAR_END_DT::DATE AS report_end,s.war,s.section_id,
       CASE WHEN s.versions=1 THEN kind END AS kind_code,
       CASE WHEN s.versions=1 THEN s.diameter_in END AS od_in,
       r.RKB_ELEVATION AS war_kb_ft, w.kb_ft, d.source_tops, d.source_depths,
       list_filter(d.possible_bottoms, lambda md: md<=w.td_md_ft) AS possible_bottoms,
       CASE WHEN NOT coalesce(r.date_sequence_valid,false) OR w.spud IS NULL
                 OR r.WAR_END_DT IS NULL OR r.WAR_END_DT::DATE<w.spud
                 THEN 'invalid chronology'
            WHEN s.versions<>1 OR kind NOT IN ('C','L') OR kind IS NULL OR coalesce(diameter_in,0)<=0
                 THEN 'no unique casing or liner size'
            WHEN coalesce(depth_count,0)<>1 THEN 'missing or competing setting depths'
            WHEN invalid_top THEN 'invalid setting interval'
            WHEN bottom_ft<=0 OR w.td_md_ft IS NULL OR bottom_ft>w.td_md_ft THEN 'invalid shoe MD'
            WHEN w.water_ft>0 AND bottom_ft<w.kb_ft+w.water_ft THEN 'above reported mudline'
            WHEN coalesce(w.kb_ft,0)<=0 OR (r.RKB_ELEVATION IS NOT NULL AND r.RKB_ELEVATION<>w.kb_ft)
                 THEN 'unverified or conflicting datum' END AS issue,
       CASE WHEN issue IS NULL THEN bottom_ft END AS shoe_md_ft
FROM specs s LEFT JOIN depths d USING (war,section_id)
JOIN df_WAR_main r ON r.SN_WAR=s.war JOIN formation_wells w ON w.api=r.API_WELL_NUMBER;

-- One observed depth per API, type and OD. Preserve the underlying inventory
-- records, including conflicting depths and repeated reports, for review.
CREATE TEMP TABLE unique_shoes AS
WITH observations AS (
    SELECT api, kind_code, od_in, count(*) AS report_rows,
           -- A section with two plausible settings can contradict a later single setting.
           list_sort(list_distinct(flatten(list(possible_bottoms)
               FILTER (WHERE issue IS DISTINCT FROM 'invalid chronology')))) AS candidate_depths,
           len(candidate_depths) AS distinct_shoes,
           first(war ORDER BY report_end,war,section_id) FILTER (WHERE issue IS NULL) AS first_war,
           min(report_end) FILTER (WHERE issue IS NULL) AS first_seen,
           first(war ORDER BY report_end,war,section_id)
               FILTER (WHERE issue IS NULL AND war_kb_ft=kb_ft) AS datum_war,
           bool_and(war_kb_ft IS NULL) FILTER (WHERE issue IS NULL) AS war_datum_missing,
           CASE WHEN distinct_shoes=1 THEN min(shoe_md_ft) END AS shoe_md_ft
    FROM shoe_records WHERE od_in>0 AND kind_code IN ('C','L') GROUP BY 1,2,3
), designs AS (
    SELECT p.api, i.CSNG_INTV_TYPE_CD AS kind_code, t.CASING_SIZE AS od_in, p.apd, p.pre_spud, p.latest,
           CASE WHEN count(DISTINCT i.SN_APD_CSG_INTV)=1 AND count(*)=1
                 AND min(t.CASING_SECTION_MD)>=min(p.kb_ft+greatest(p.water_ft,0))
                THEN min(t.CASING_SECTION_MD) END AS planned_shoe_ft
    FROM permit_timeline p JOIN df_apd_casing_intervals i ON p.apd=i.SN_APD_FK
    JOIN df_apd_casing_sectons t ON i.SN_APD_CSG_INTV=t.SN_APD_CSNG_INTV_FK
    WHERE (p.pre_spud OR p.latest) AND p.kb_ft=p.planned_kb_ft AND p.kb_ft>0
      AND t.CASING_SIZE>0 AND i.CSNG_INTV_TYPE_CD IN ('C','L')
    GROUP BY 1,2,3,4,5,6
), planned AS (
    SELECT api,kind_code,od_in,apd,planned_shoe_ft FROM designs WHERE pre_spud
), revised AS (
    SELECT api,kind_code,od_in,apd AS latest_apd,planned_shoe_ft AS latest_shoe_ft FROM designs WHERE latest
)
SELECT * FROM observations FULL JOIN planned USING(api,kind_code,od_in)
FULL JOIN revised USING(api,kind_code,od_in);

CREATE TEMP TABLE casing_positions AS
WITH markers AS (
    SELECT api,marker,'EOR' AS origin, comparison_status, eor_md_ft AS marker_md_ft,
           eor_ids AS marker_reports, plan_md_ft, shift_ft, marker AS source_event, NULL::BIGINT[] AS marker_rows
    FROM formation_comparison
    UNION ALL
    SELECT m.api, marker_name(m.event), 'Paleo', m.selection_status,
           CASE WHEN m.rkb_ft=w.kb_ft AND m.md_ft<=w.td_md_ft THEN m.md_ft END,
           m.report_ids, c.plan_md_ft, NULL, m.event,m.source_rows
    FROM geo_markers m JOIN formation_wells w USING(api)
    LEFT JOIN formation_comparison c ON m.api=c.api AND marker_name(m.event)=c.marker
    WHERE m.sample_context IS NULL
)
SELECT w.field,w.well,m.*,s.* EXCLUDE(api),
       s.planned_shoe_ft-m.plan_md_ft AS planned_shoe_minus_plan_ft,
       s.planned_shoe_ft-m.marker_md_ft AS original_shoe_minus_pick_ft,
       s.shoe_md_ft-m.marker_md_ft AS shoe_minus_pick_ft,
       CASE WHEN m.marker_md_ft IS NULL THEN 'marker unresolved'
            WHEN s.shoe_md_ft IS NULL THEN 'shoe unresolved'
            WHEN s.war_datum_missing THEN 'same API MD, WAR datum missing'
            ELSE 'matching datum' END AS depth_status
FROM markers m JOIN formation_wells w USING(api) LEFT JOIN unique_shoes s USING(api);
