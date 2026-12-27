"""Read well and field geology from a single local data publication."""

from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from math import isfinite
from pathlib import Path

import duckdb

from well_research_current import ResearchDataError
from well_research_engineering_catalog import source_info
from well_research_sources import Sources


SQL_DIR = Path(__file__).with_name("geology")
FLOW_FILE = "geology/shallow_flows.parquet"


def sha256_file(path):
    digest = sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_geology_sql(con, name):
    con.execute((SQL_DIR / f"{name}.sql").read_text(encoding="utf-8"))


def prepare_markers(con, picks=None):
    con.execute("""
        CREATE TEMP TABLE geo_manual (
            api VARCHAR, event VARCHAR, report_id VARCHAR, source_row BIGINT,
            PRIMARY KEY (api, event)
        )
    """)
    if picks:
        con.executemany(
            "INSERT INTO geo_manual VALUES (?, ?, ?, ?)",
            [(p["api"], p["event"], p["report_id"], p["source_row"]) for p in picks],
        )
    run_geology_sql(con, "select_markers")


def prepare_casing(con, picks, paleo_available):
    if paleo_available:
        prepare_markers(con, picks)
    else:
        con.execute("""
            CREATE TEMP TABLE geo_markers (
                api VARCHAR, event VARCHAR, selection_status VARCHAR, rkb_ft DOUBLE,
                md_ft DOUBLE, report_ids VARCHAR[], source_rows BIGINT[], sample_context VARCHAR
            )
        """)
    run_geology_sql(con, "casing_markers")


PALEO = ("df_paleo_reports", "df_paleo_picks")
CASING = (
    "df_apd_main", "df_apd_geologic", "df_apd_casing_intervals", "df_apd_casing_sectons",
    "df_eor_mv_eor_mainquery", "df_eor_mv_eor_geomarkers", "df_WAR_main",
    "df_mv_war_tubular_summaries", "df_mv_war_tubular_summaries_prop",
)
HYDROCARBONS = (
    "df_ihl_intervals", "df_eor_mv_eor_mainquery", "df_eor_mv_hcbearing_intervals",
    "df_eor_mv_eor_hydrobarbtypecodes", "df_WAR_main", "df_open_hole_runs",
)

# Restrict large inputs before grouping or interpolating. Child rows without an API
# are joined to their exact parent report by the same SQL used for validation.
_SCOPES = {
    "df_points": '"API Number" IN (SELECT api FROM selected)',
    "df_apd_geologic": "SN_APD IN (SELECT SN_APD FROM df_apd_main)",
    "df_apd_casing_intervals": "SN_APD_FK IN (SELECT SN_APD FROM df_apd_main)",
    "df_apd_casing_sectons": "SN_APD_CSNG_INTV_FK IN (SELECT SN_APD_CSG_INTV FROM df_apd_casing_intervals)",
    "df_mv_war_tubular_summaries": "SN_WAR_FK IN (SELECT SN_WAR FROM df_WAR_main)",
    "df_mv_war_tubular_summaries_prop": "SN_WAR_FK IN (SELECT SN_WAR FROM df_WAR_main)",
    "df_open_hole_runs": "SN_WAR_FK IN (SELECT SN_WAR FROM df_WAR_main)",
    "df_eor_mv_eor_geomarkers": "SN_EOR_FK IN (SELECT SN_EOR FROM df_eor_mv_eor_mainquery)",
    "df_eor_mv_hcbearing_intervals": "SN_EOR_FK IN (SELECT SN_EOR FROM df_eor_mv_eor_mainquery)",
    "df_eor_mv_eor_hydrobarbtypecodes": "true",
}


def _rows(con, sql, params=None):
    result = con.execute(sql, params or [])
    keys = [column[0].lower() for column in result.description]
    return [
        {key: None if isinstance(value, float) and not isfinite(value) else value for key, value in zip(keys, row)}
        for row in result.fetchall()
    ]


def _observations(con):
    return _rows(con, """
        SELECT o.api,o.event,o.report_id,o.source_row,o.header_row,o.report_date,o.release_date,
               o.md_ft,o.tvd_ft,o.subsea_ft,o.rkb_ft,o.water_depth_ft,o.confidence,o.at_in,
               o.ecozone,o.sample_context,o.source_file,o.header_file,o.source_remarks,
               m.selection_status,coalesce(m.md_ft IS NOT NULL AND list_contains(m.source_rows,o.source_row),false)
                 AS selected,
               coalesce(o.sample_context IS NULL AND o.at_in='AT' AND o.subsea_ft>=greatest(o.water_depth_ft,0),
                        false) AS selectable
        FROM geo_observations o JOIN geo_markers m ON o.api=m.api AND o.event IS NOT DISTINCT FROM m.event
        ORDER BY o.api,o.md_ft,o.report_id,o.source_row
    """)


def _check_picks(con, picks):
    if picks and con.execute("""
        SELECT count(*) FROM geo_markers
        WHERE requested_report_id IS NOT NULL AND selection_status='manual'
    """).fetchone()[0] != len(picks):
        raise ValueError("Selected Paleo observation does not resolve to a valid event top")


def _available(data, name):
    return any(item["source"] == name and item["status"] != "unavailable" for item in data["sources"])


class Geology:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()

    @contextmanager
    def _publication(self, names, version=None):
        path = self.directory / "pipeline_manifest.json"
        if any(self.directory.glob(".etl-rollback-*")):
            raise ResearchDataError("Data publication is being updated. Retry after it finishes.")
        current = sha256_file(path)
        if version and version != current:
            raise ValueError("Data publication changed. Retrieve current geology records to choose Paleo observations.")
        manifest = Sources(self.directory).publication
        data = {
            "version": current, "completed_at": manifest["completed_at"],
            "sources": source_info(manifest.get("geology_sources", {}), *names) if names else [],
        }
        with duckdb.connect(config={"threads": 2}) as con:
            yield con, data, {row["file"]: row for row in manifest["outputs"]}
        if sha256_file(path) != current or any(self.directory.glob(".etl-rollback-*")):
            raise ResearchDataError("Data publication changed during this query. Retry with the current release.")

    @contextmanager
    def _scope(self, con, files, apis, tables):
        con.execute("CREATE TEMP TABLE selected AS SELECT DISTINCT unnest(?::VARCHAR[]) AS api", [apis])
        stamps = {}
        for name in dict.fromkeys(tables):
            file = f"{name}.parquet"
            path = self.directory / file
            if (file not in files or not path.is_file() or path.resolve().parent != self.directory.resolve()
                    or path.stat().st_size != files[file]["bytes"]):
                raise ResearchDataError(f"Unpublished or missing geology input: {file}")
            stamps[path] = path.stat()
            if files[file].get("sha256") and sha256_file(path) != files[file]["sha256"]:
                raise ResearchDataError(f"Geology input differs from the verified release: {file}")
            con.read_parquet(str(path)).create_view("src_" + name)
            clause = _SCOPES.get(name, "API_WELL_NUMBER IN (SELECT api FROM selected)")
            con.execute(f"CREATE TEMP VIEW {name} AS SELECT * FROM src_{name} WHERE {clause}")
        yield
        for path, before in stamps.items():
            after = path.stat()
            if (before.st_ino, before.st_mtime_ns, before.st_size) != (after.st_ino, after.st_mtime_ns, after.st_size):
                raise ResearchDataError("Geology input changed during this query. Retry with the current release.")

    def coverage(self, apis):
        with self._publication(("paleo",)) as (con, data, files):
            if not _available(data, "paleo"):
                return {**data, "wells": [{"api": api, "marker_count": None} for api in apis]}
            with self._scope(con, files, apis, PALEO):
                prepare_markers(con)
                data["wells"] = _rows(con, """
                    SELECT s.api, count(p.event) FILTER (WHERE p.sample_context IS NULL) AS marker_count
                    FROM selected s LEFT JOIN geo_markers p USING (api)
                    GROUP BY s.api ORDER BY s.api
                """)
        return data

    def markers(self, apis, picks, version):
        with self._publication(("paleo",), version) as (con, data, files):
            if not _available(data, "paleo"):
                if picks:
                    raise ValueError("Paleo unavailable")
                return {**data, "markers": [], "comparisons": [], "observations": []}
            with self._scope(con, files, apis, (*PALEO, "df_boreholes", "df_points")):
                prepare_markers(con, picks)
                _check_picks(con, picks)
                run_geology_sql(con, "marker_correlation")
                data["observations"] = _observations(con)
                data["markers"] = _rows(con, """
                    FROM geo_correlated WHERE sample_context IS NULL ORDER BY api,subsea_ft,event
                """)
                data["comparisons"] = _rows(con, "FROM geo_field_comparisons ORDER BY a_subsea_ft,event")
        return data

    def flows(self, apis):
        with self._publication(("shallow_flow",)) as (con, data, _):
            if not _available(data, "shallow_flow"):
                return {**data, "flows": []}
            sources = Sources(self.directory)
            artifact = sources.artifact(FLOW_FILE)
            if sources.manifest["source_pipeline_manifest"]["sha256"] != data["version"]:
                raise ResearchDataError("Shallow-flow comparisons unavailable for this publication")
            expected_hash = next(row.get("sha256") for row in sources.manifest["outputs"] if row["file"] == FLOW_FILE)
            if not expected_hash:
                raise ResearchDataError("Published shallow-flow comparisons lack a content digest")
            data["artifact"] = _rows(con, "SELECT count(*) AS rows FROM read_parquet(?)", [str(artifact)])[0]
            data["flows"] = _rows(con, """
                SELECT * FROM read_parquet(?)
                WHERE event_api IN (SELECT unnest(?::VARCHAR[])) OR offset_api IN (SELECT unnest(?::VARCHAR[]))
                ORDER BY source_page,source_row,surface_distance_km,offset_api,diameter_in DESC,shoe_md_ft
            """, [str(artifact), apis, apis])
        return data

    def well(self, api, picks, version, sections):
        names = []
        if {"paleo", "casing", "time"} & sections:
            names.append("paleo")
        if "time" in sections:
            names.append("velocity")
        if "fluids" in sections:
            names.append("ihl_bbg3")
        with self._publication(names, version) as (con, data, files):
            paleo = _available(data, "paleo")
            if picks and not paleo:
                raise ValueError("Paleo is unavailable for the requested release or section.")
            velocity = _available(data, "velocity")
            ihl = _available(data, "ihl_bbg3")
            tables = ["df_boreholes"]
            if "casing" in sections:
                tables.extend(CASING)
            if paleo:
                tables.extend(PALEO)
            if velocity:
                tables.append("df_velocity_stations")
            if ihl:
                tables.extend(HYDROCARBONS)
            with self._scope(con, files, [api], tables):
                header = con.execute("SELECT trim(FIELD) FROM df_boreholes LIMIT 1").fetchone()
                if not header:
                    raise ResearchDataError(f"Borehole not found: {api}")
                data.update(api=api, field=header[0])
                if "casing" in sections:
                    prepare_casing(con, picks, paleo_available=paleo)
                    data.update(
                        markers=_rows(con, "FROM formation_comparison ORDER BY coalesce(eor_md_ft,plan_md_ft),marker"),
                        records=_rows(con, "FROM formation_records ORDER BY record_date,report_id,md_ft"),
                        permits=_rows(con, "FROM permit_timeline ORDER BY filed,apd"),
                        plans=_rows(con, """
                            SELECT p.api,p.apd,p.filed,p.pre_spud,p.latest,p.planned_kb_ft,
                                   i.SN_APD_CSG_INTV AS section_id,i.CSNG_INTV_TYPE_CD AS kind_code,
                                   t.CASING_SIZE AS od_in,t.CASING_SECTION_MD AS planned_shoe_ft
                            FROM permit_timeline p JOIN df_apd_casing_intervals i ON p.apd=i.SN_APD_FK
                            JOIN df_apd_casing_sectons t ON i.SN_APD_CSG_INTV=t.SN_APD_CSNG_INTV_FK
                            WHERE i.CSNG_INTV_TYPE_CD IN ('C','L') ORDER BY p.filed,p.apd,t.CASING_SECTION_MD
                        """),
                        shoes=_rows(con, "FROM shoe_records ORDER BY report_end,war,section_id"),
                        positions=_rows(con, """
                            FROM casing_positions WHERE marker IS NOT NULL
                            ORDER BY marker_md_ft,marker,origin,kind_code,od_in DESC
                        """),
                    )
                elif paleo:
                    prepare_markers(con, picks)
                _check_picks(con, picks)
                if "paleo" in sections:
                    data["observations"] = _observations(con) if paleo else []
                if "time" in sections:
                    data.update(times=[], stations=[])
                if "fluids" in sections:
                    data.update(intervals=[], logs=[])
                if velocity:
                    data["stations"] = _rows(con, """
                        SELECT survey_date,subsea_depth_ft,one_way_time,source_row,source_end_row,comment
                        FROM df_velocity_stations ORDER BY survey_date,subsea_depth_ft,source_row
                    """)
                    if paleo:
                        run_geology_sql(con, "marker_time")
                        data["times"] = _rows(con, """
                            FROM geo_time_ties WHERE sample_context IS NULL
                            ORDER BY survey_date,subsea_ft,event
                        """)
                if ihl:
                    run_geology_sql(con, "hydrocarbon_evidence")
                    data["intervals"] = _rows(con, """
                        FROM hydrocarbon_comparison ORDER BY ihl_top_md_ft,source_table,source_row,eor_id,eor_interval_id
                    """)
                    data["logs"] = _rows(con, """
                        FROM hydrocarbon_logs
                        ORDER BY run_date,war_id,run_id,source_table,source_row,eor_id,eor_interval_id
                    """)
        return data
