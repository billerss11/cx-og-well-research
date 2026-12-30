"""Select reported markers eligible for a calibrated seismic tie."""

from __future__ import annotations

from dataclasses import dataclass

import duckdb

from well_research_core import ResearchDataError
from well_research_geology_data import Geology, PALEO, _available, prepare_markers


@dataclass(frozen=True)
class Marker:
    kind: str
    source: str
    md_ft: float
    tvd_ft: float | None
    record_ids: tuple[str, ...] = ()
    label: str | None = None
    minimum_subsea_ft: float = 0


WAR = ("df_WAR_main", "df_mv_war_tubular_summaries", "df_mv_war_tubular_summaries_prop")
EOR = ("df_eor_mv_eor_mainquery", "df_eor_mv_eor_mainquery_prop", "df_eor_mv_eor_completions",
       "df_eor_mv_eor_perf_intervals")


def geology_rows(data_dir, tracks, source):
    geology = Geology(data_dir)
    with geology._publication((source,)) as (con, publication, files):
        if not _available(publication, source):
            raise ResearchDataError(f"Published {source} records are unavailable.")
        tables = PALEO if source == "paleo" else ("df_velocity_stations",)
        with geology._scope(con, files, list(tracks), tables):
            if source == "velocity":
                return con.execute("""
                    SELECT API_WELL_NUMBER, survey_date, subsea_depth_ft, one_way_time
                    FROM df_velocity_stations
                """).fetchall()
            prepare_markers(con)
            return con.execute("""
                SELECT api, event, md_ft, tvd_ft, rkb_ft, report_ids
                FROM geo_markers WHERE selection_status = 'automatic' ORDER BY api, md_ft, event
            """).fetchall()


def _casing(con, tracks):
    rows = con.execute("""
        WITH reports AS (
            SELECT DISTINCT trim(API_WELL_NUMBER) AS api, trim(SN_WAR) AS war_id, WAR_START_DT::DATE AS start_date,
                WAR_END_DT::DATE AS end_date, RKB_ELEVATION AS rkb, WATER_DEPTH AS water
            FROM df_WAR_main WHERE date_sequence_valid AND WAR_END_DT >= WAR_START_DT
              AND nullif(trim(SN_WAR), '') IS NOT NULL
              AND regexp_full_match(trim(API_WELL_NUMBER), '[0-9]{12}')
        ), keyed AS (
            SELECT *, count(*) OVER (PARTITION BY war_id) AS header_count
            FROM reports WHERE war_id IN (SELECT war_id FROM reports WHERE api IN (SELECT unnest(?)))
        ), specs AS (
            SELECT trim(SN_WAR_FK) AS war_id, SN_WAR_CSNG_INTV::VARCHAR AS section_id,
                list_sort(list(DISTINCT struct_pack(kind := nullif(trim(CSNG_INTV_TYPE_CD), ''),
                    diameter := CASE WHEN isfinite(CASING_SIZE) AND CASING_SIZE > 0 THEN CASING_SIZE END))) AS specs
            FROM df_mv_war_tubular_summaries WHERE trim(SN_WAR_FK) IN (SELECT war_id FROM keyed)
            GROUP BY 1, 2
        ), settings AS (
            SELECT trim(SN_WAR_FK) AS war_id, nullif(trim(SN_WAR_CSNG_INTV_FK), '') AS section_id,
                list_sort(list(DISTINCT struct_pack(top := CSNG_SETTING_TOP_MD, shoe := CSNG_SETTING_BOTM_MD))) AS depths
            FROM df_mv_war_tubular_summaries_prop WHERE trim(SN_WAR_FK) IN (SELECT war_id FROM keyed)
            GROUP BY 1, 2
        ), sections AS (
            SELECT war_id, section_id, specs, depths FROM specs FULL JOIN settings USING (war_id, section_id)
        ), inventories AS (
            SELECT war_id, list_sort(list(struct_pack(specs := specs, depths := depths,
                                                      missing_section_id := section_id IS NULL))) AS inventory
            FROM sections GROUP BY war_id
        ), latest AS (
            SELECT api, war_id, rkb, water, header_count, inventory FROM keyed JOIN inventories USING (war_id)
            WHERE api IN (SELECT unnest(?)) QUALIFY end_date = max(end_date) OVER (PARTITION BY api)
        ), resolved AS (
            SELECT api, min(war_id) AS war_id, min(rkb) AS rkb, min(water) FILTER (WHERE isfinite(water)) AS water
            FROM latest GROUP BY api
            HAVING bool_and(header_count = 1) AND count(DISTINCT (inventory, rkb, water)) = 1
        )
        SELECT api, war_id, section_id, rkb, water, specs[1].diameter, depths[1].shoe
        FROM resolved JOIN sections USING (war_id)
        WHERE section_id IS NOT NULL AND len(specs) = 1 AND len(depths) = 1
          AND specs[1].kind IN ('C', 'L') AND specs[1].diameter > 0
          AND isfinite(depths[1].top) AND isfinite(depths[1].shoe)
          AND depths[1].top >= 0 AND depths[1].shoe > depths[1].top
          AND (specs[1].kind <> 'L' OR depths[1].top > 0)
        ORDER BY api, depths[1].shoe, section_id
    """, [list(tracks), list(tracks)]).fetchall()
    for api, war, section, rkb, water, diameter, md in rows:
        if rkb == tracks[api]["msl_rkb_ft"]:
            yield api, (Marker("casing_shoe", "war", md, None, (f"{war}/{section}",), f"{diameter:g}″",
                               max(water or 0, 0)),)


def _perforations(con, tracks):
    rows = con.execute("""
        WITH headers AS (
            SELECT DISTINCT trim(SN_EOR) AS eor_id, trim(API_WELL_NUMBER) AS api, BOREHOLE_STAT_DT
            FROM df_eor_mv_eor_mainquery WHERE nullif(trim(SN_EOR), '') IS NOT NULL
        ), reports AS (
            SELECT eor_id, min(api) AS api FROM headers
            WHERE eor_id IN (SELECT eor_id FROM headers WHERE api IN (SELECT unnest(?)))
            GROUP BY eor_id HAVING count(*) = 1
        ), total_depths AS (
            SELECT trim(SN_EOR) AS eor_id, min(BH_TOTAL_MD) AS total_md, min(WELL_BORE_TVD) AS total_tvd
            FROM df_eor_mv_eor_mainquery_prop GROUP BY 1
            HAVING count(DISTINCT (BH_TOTAL_MD, WELL_BORE_TVD)) = 1
        ), completion_links AS (
            SELECT trim(SN_EOR_WELL_COMP) AS completion_id, min(trim(SN_EOR_FK)) AS eor_id
            FROM df_eor_mv_eor_completions WHERE nullif(trim(SN_EOR_WELL_COMP), '') IS NOT NULL
            GROUP BY 1 HAVING count(DISTINCT coalesce(trim(SN_EOR_FK), '')) = 1
        ), perforations AS (
            SELECT trim(SN_EOR_WELL_COMP_FK) AS completion_id, PERF_TOP_MD AS top_md, PERF_BASE_MD AS base_md,
                   min(PERF_TOP_TVD) AS top_tvd, min(PERF_BOTM_TVD) AS base_tvd
            FROM df_eor_mv_eor_perf_intervals GROUP BY 1, 2, 3
            HAVING count(DISTINCT (PERF_TOP_TVD, PERF_BOTM_TVD)) = 1
        )
        SELECT api, eor_id, completion_id, total_md, total_tvd, top_md, base_md, top_tvd, base_tvd
        FROM reports JOIN total_depths USING (eor_id) JOIN completion_links USING (eor_id)
        JOIN perforations USING (completion_id)
        WHERE top_md > 0 AND base_md > top_md AND base_md <= total_md
          AND top_tvd > 0 AND top_tvd <= top_md AND base_tvd > 0 AND base_tvd <= base_md
          AND abs(base_tvd - top_tvd) <= base_md - top_md AND total_tvd > 0 AND total_tvd <= total_md
        ORDER BY api, eor_id, completion_id, top_md, base_md
    """, [list(tracks)]).fetchall()
    for api, eor, completion, total_md, total_tvd, top_md, base_md, top_tvd, base_tvd in rows:
        _, _, survey_md, survey_tvd = tracks[api]["stations"][-1]
        if abs(total_md - survey_md) <= 0.5 and abs(total_tvd - survey_tvd) <= 0.5:
            ids = (f"{eor}/{completion}",)
            yield api, (Marker("perforation_top", "eor", top_md, top_tvd, ids),
                        Marker("perforation_bottom", "eor", base_md, base_tvd, ids))


def _stamp(path):
    info = path.stat()
    return info.st_ino, info.st_size, info.st_mtime_ns


def _reported_rows(data_dir, tracks, tables, load):
    paths = [data_dir / f"{table}.parquet" for table in tables]
    if any(path.resolve().parent != data_dir for path in paths) or any(data_dir.glob(".etl-rollback-*")):
        raise ResearchDataError("Published borehole inputs are unavailable.")
    snapshots = [_stamp(path) for path in paths]
    with duckdb.connect(config={"threads": 2}) as con:
        for table, path in zip(tables, paths, strict=True):
            con.read_parquet(str(path)).create_view(table)
        rows = list(load(con, tracks))
    if any(_stamp(path) != before for path, before in zip(paths, snapshots, strict=True)) or any(data_dir.glob(".etl-rollback-*")):
        raise ResearchDataError("Published borehole inputs changed during the query.")
    return rows


def reported_markers(data_dir, tracks):
    markers = {api: [] for api in tracks}
    datasets = []
    warnings = []
    if not tracks:
        return markers, datasets, warnings

    datasets.extend(("paleo_reports", "paleo_picks"))
    try:
        rows = geology_rows(data_dir, tracks, "paleo")
    except (OSError, ResearchDataError, duckdb.Error):
        warnings.append("Published Paleo markers are unavailable for the seismic tie.")
    else:
        for api, event, md, tvd, rkb, ids in rows:
            if rkb == tracks[api]["msl_rkb_ft"] and tvd is not None:
                markers[api].append((Marker("paleo", "paleo", md, tvd, tuple(ids or ()), event),))
    sources = (
        ("WAR casing", WAR, _casing, ("war_main", "war_tubular", "war_tubular_prop")),
        ("EOR perforation", EOR, _perforations, ("eor_main", "eor_main_prop", "eor_completions", "eor_perf")),
    )
    for name, tables, load, keys in sources:
        datasets.extend(keys)
        try:
            rows = _reported_rows(data_dir, tracks, tables, load)
        except (OSError, ResearchDataError, duckdb.Error):
            warnings.append(f"Published {name} markers are unavailable for the seismic tie.")
        else:
            for api, group in rows:
                markers[api].append(group)
    return markers, datasets, warnings
