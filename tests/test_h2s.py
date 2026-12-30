import hashlib
import json

import duckdb
import pandas as pd
import pytest

from cx_og_research import build_parser, run
from well_research_indicators import GulfEngineeringRepository, GulfEngineeringVersionChanged
from well_research_msl import COORDINATE_VERSION


WELL = "001234567890"
NEARBY = "001234567891"
EMPTY = "001234567892"
OUTSIDE = "001234567893"
WAR_TEXT = "H₂S alarm activated.\nSensor peaked at 29 ppm."
FLAGS = {"apd": 2, "known": 1, "apm": 1, "yes": 1, "war": 1, "narrative": 1, "chemistry": 1}


@pytest.fixture()
def publication(tmp_path):
    wells = pd.DataFrame([
        dict(API_WELL_NUMBER=api, REGION_CODE="G", WELL_NAME=api, FIELD="GC640", BOTM_FLD_NAME_CD="GC640",
             WATER_DEPTH=100, RKB_ELEVATION=35, SURF_AREA_CODE="GC", BOTM_AREA_CODE="GC",
             SURF_BLOCK_NUMBER=block, BOTM_BLOCK_NUMBER=block, SURF_LONGITUDE=-90, SURF_LATITUDE=27,
             SURF_LONGITUDE_WGS84=-90, SURF_LATITUDE_WGS84=27, BOTM_LONGITUDE_WGS84=-90, BOTM_LATITUDE_WGS84=27)
        for api, block in [(WELL, "640"), (NEARBY, "640"), (EMPTY, "640"), (OUTSIDE, "641")]
    ])
    wells.attrs["coordinate_version"] = COORDINATE_VERSION
    wells.to_parquet(tmp_path / "df_boreholes.parquet")

    reports = tmp_path / "app_ready" / "versions" / "test" / "engineering"
    reports.mkdir(parents=True)
    tables = {
        "df_gom_production": 'SELECT DATE \'2024-03-01\' AS "Production Date"',
        "df_apd_main": f"""
            SELECT * FROM (VALUES ('101', '{WELL}', '3/31/2024 4:30:00 PM'),
                ('102', '{WELL}', '2024-02-01'), ('201', '{NEARBY}', '2024-03-01'),
                ('301', '{NEARBY}', '2024-03-01'), ('301', '{OUTSIDE}', '2024-03-01'),
                ('302', '{NEARBY}', '2024-04-01'), ('303', '{NEARBY}', NULL))
            t(SN_APD, API_WELL_NUMBER, APD_STATUS_DT)
        """,
        "df_apd_geologic": """
            SELECT * FROM (VALUES (101, ' known ', 14500), (101, ' known ', 14500), (102, 'Unknown', 0),
                (201, 'Absent', -1), (301, 'Known', 123), (302, 'Known', 456), (303, 'Known', 789))
            t(SN_APD, H2S_DESIGNATION, H2S_ACTVTN_PLAN_TVD)
        """,
        "df_apm_applications": f"""
            SELECT * FROM (VALUES ('a1', '{WELL}', DATE '2024-03-31', DATE '2024-04-01'),
                ('a2', '{WELL}', NULL, DATE '2024-03-01'), ('b1', '{NEARBY}', DATE '2024-03-03', NULL))
            t(application_id, api_well_number, submitted_date, application_status_date)
        """,
        "df_apm_questions": """
            SELECT application_id AS SN_APM_QA, application_id AS SN_APM_FK,
                'Is H2S present in the well? Comment if yes.' AS QUESTION FROM df_apm_applications
        """,
        "df_apm_question_responses": """
            SELECT * FROM (VALUES ('a1', ' yEs ', 'See description.'), ('a2', NULL, 'No'),
                ('b1', 'OTHER', 'YES')) t(SN_APM_QA, RESPONSECODE, QA_RESPONSE_TXT)
        """,
        "df_WAR_main": f"""
            SELECT * FROM (VALUES ('r1', '{WELL}', DATE '2024-03-31'), ('r2', '{NEARBY}', DATE '2024-03-01'),
                ('r3', '{NEARBY}', DATE '2024-04-01'), ('r4', '{OUTSIDE}', DATE '2024-03-01'))
            t(SN_WAR, API_WELL_NUMBER, WAR_END_DT)
        """,
        "df_WAR": f"""
            SELECT * FROM (VALUES ('r1', '{WAR_TEXT}'), ('r2', 'H2SO4'), ('r3', 'H2S'), ('r4', 'H2S drill'))
            t(SN_WAR, TEXT_REMARK)
        """,
        "df_apm_main_prop_narrative": """
            SELECT 'a2' AS SN_APM, 'Hydrogen sulphide precautions.' AS PROCEDURAL_NARRATIVE
        """,
        "chemistry": f"""
            SELECT *, '{WELL}' AS api, 'r1' AS source_id, 'df_WAR' AS source_table, 'row1' AS source_row_id,
                '20' AS value_text, 'ppm' AS unit, 'breathing_zone' AS fluid_context,
                'measured' AS evidence_class, 'less_than' AS qualifier, TRUE AS is_uncertain,
                'H2S below 20 ppm' AS evidence_text
            FROM (VALUES ('H2S', DATE '2024-03-31', DATE '2024-03-31', 1),
                ('H2S', DATE '2024-03-31', DATE '2024-04-01', 2), ('H2S', NULL, DATE '2024-03-01', 3),
                ('CO2', DATE '2024-03-31', DATE '2024-03-31', 4))
            t(analyte, stated_test_date, source_date, value_start)
        """,
    }
    with duckdb.connect() as connection:
        for name, query in tables.items():
            folder = reports if name == "chemistry" else tmp_path
            connection.execute(f"CREATE TEMP TABLE {name} AS {query}")
            connection.execute(f"COPY {name} TO ? (FORMAT PARQUET)", [str(folder / f"{name}.parquet")])

    pipeline = b'{"schema_version":1,"status":"success","completed_at":"2024-04-01","outputs":[]}'
    (tmp_path / "pipeline_manifest.json").write_bytes(pipeline)
    chemistry = reports / "chemistry.parquet"
    manifest = json.dumps({
        "schema_version": 1, "source_pipeline_manifest": {"sha256": hashlib.sha256(pipeline).hexdigest()},
        "outputs": [{"file": "engineering/chemistry.parquet", "bytes": chemistry.stat().st_size}],
    }).encode()
    (reports.parent / "manifest.json").write_bytes(manifest)
    (tmp_path / "app_ready" / "current.json").write_text(json.dumps({
        "schema_version": 1, "version_dir": "versions/test", "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
    }))
    return tmp_path


def query(directory, *tokens):
    result, status = run(build_parser().parse_args(["--data-dir", str(directory), *tokens]))
    assert status == 0, result
    return result


def test_well_h2s_preserves_dated_evidence(publication):
    result = query(publication, "well", "h2s", WELL)
    data = result["data"]
    assert data["api"] == WELL
    assert data["cutoff_month"] == data["latest_month"] == "2024-03"
    assert not result["warnings"]
    for record in data["records"]:
        assert record["api"] == WELL
    assert [r["date"] for r in data["records"]] == sorted((r["date"] for r in data["records"]), reverse=True)
    assert [(r["id"], r["designation"], r["activation_tvd_ft"]) for r in data["records"] if r["kind"] == "apd"] == [
        ("101", "Known", 14500), ("102", "Unknown", None),
    ]
    assert [(r["answer"], r["date_basis"]) for r in data["records"] if r["kind"] == "apm"] == [
        ("yes", "apm_submitted"), ("no", "apm_status"),
    ]
    assert [r["text"] for r in data["records"] if r["kind"] == "war"] == [WAR_TEXT]
    chemistry = [r for r in data["records"] if r["kind"] == "chemistry"]
    assert [(r["value_start"], r["date_basis"]) for r in chemistry] == [(1, "stated_test"), (3, "source_report")]
    assert all(r["qualifier"] == "less_than" and r["is_uncertain"] for r in chemistry)
    assert all(r["fluid_context"] == "breathing_zone" for r in chemistry)
    early = query(publication, "well", "h2s", WELL, "--cutoff-month", "2024-02")["data"]
    assert [r["id"] for r in early["records"]] == ["102"]


def test_regional_h2s_counts_before_focus_and_exports_all_sources(publication):
    selection = ("--metric", "h2s_history", "--block", "GC640", "--page-size", "1")
    full = query(publication, "wells", "indicators", *selection)["data"]
    assert full["population"] == full["matching"] == 3
    assert (full["known"], full["unknown"]) == (2, 1)
    assert full["h2s_counts"] == FLAGS
    assert full["rows"][0]["metric_value"] == "h2s_both"
    assert full["selected_apis"] == [WELL, NEARBY, EMPTY]
    focus = query(publication, "wells", "indicators", *selection, "--h2s-focus", "war")["data"]
    assert focus["h2s_counts"] == FLAGS
    assert focus["matching"] == 1 and focus["selected_apis"] == [WELL]
    assert focus["rows"][0]["engineering"] == {f"h2s_{key}": True for key in FLAGS}
    evidence = query(publication, "wells", "indicator-evidence", *selection, "--h2s-focus", "war", "--page", "2")["data"]
    records = query(publication, "well", "h2s", WELL)["data"]["records"]
    api_record = {key: value for key, value in records[1].items() if key != "api"}
    assert evidence["rows"] == [{"api_well_number": WELL, **api_record}]
    assert evidence["total_count"] == len(records)
    with pytest.raises(ValueError, match="--h2s-focus requires"):
        query(publication, "wells", "indicators", "--h2s-focus", "war")


def test_same_report_remarks_have_stable_page_boundaries(publication):
    pd.DataFrame({"SN_WAR": ["r1", "r1"], "TEXT_REMARK": ["B H2S", "A H2S"]}).to_parquet(
        publication / "df_WAR.parquet"
    )
    args = ("wells", "indicator-evidence", "--metric", "h2s_history", "--api", WELL, "--page-size", "1")
    rows = [query(publication, *args, "--page", str(page))["data"]["rows"][0] for page in (1, 2)]
    assert [(row["id"], row["text"]) for row in rows] == [("r1", "A H2S"), ("r1", "B H2S")]


def test_h2s_publication_changes_and_missing_sources(publication):
    engine = GulfEngineeringRepository(publication)
    initial_version = engine.version
    (publication / "df_WAR.parquet").unlink()
    assert engine.version != initial_version
    missing = query(publication, "well", "h2s", WELL)
    assert "H₂S source unavailable: Well Activity Report remarks." in missing["warnings"]
    assert all(row["kind"] != "war" for row in missing["data"]["records"])
    (publication / "df_gom_production.parquet").unlink()
    unavailable = query(publication, "well", "h2s", WELL)["data"]
    assert unavailable["cutoff_month"] is None and unavailable["records"] == []
    assert query(publication, "well", "h2s", WELL, "--cutoff-month", "2024-03")["data"]["records"]
    (publication / ".etl-rollback-test").mkdir()
    with pytest.raises(GulfEngineeringVersionChanged, match="being published"):
        query(publication, "well", "h2s", WELL)
