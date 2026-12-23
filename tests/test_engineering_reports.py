import hashlib
import json

from cx_og_research import build_parser, run
from well_research_current import well_corrections


API = "608114035501"


def test_engineering_reads_current_publication_only(tmp_path, write_parquet):
    root = tmp_path / "app_ready"
    version = root / "versions" / "test"
    reports = version / "engineering"
    reports.mkdir(parents=True)
    pipeline = tmp_path / "pipeline_manifest.json"
    pipeline.write_text('{"schema_version": 1, "status": "success", "completed_at": "current", "outputs": []}')
    common = {"api": API, "field": "GC338", "lease": "G21790"}
    tests = [
        dict(common, interval_code="S01", test_date="2008-08-08", source_page=p)
        for p in (17, 24)
    ]
    write_parquet(reports, "well_tests.parquet", tests)
    write_parquet(reports, "sands.parquet", [
        dict(common, interval_code="S01", sand_id=None, match_status="unresolved_play"),
    ])
    write_parquet(reports, "chemistry.parquet", [
        dict(common, source_date="2010-01-01", analyte="H2S", qualifier="less_than",
             value=5, unit="ppm", evidence_text="H2S below 5 ppm"),
    ])
    manifest = json.dumps({
        "schema_version": 1,
        "source_pipeline_manifest": {"sha256": hashlib.sha256(pipeline.read_bytes()).hexdigest()},
        "outputs": [
            {"file": f"engineering/{p.name}", "bytes": p.stat().st_size,
             "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
            for p in reports.iterdir()
        ],
    }).encode()
    (version / "manifest.json").write_bytes(manifest)
    (root / "current.json").write_text(json.dumps({
        "schema_version": 1, "version_dir": "versions/test",
        "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
    }))

    def query(*args, expected_error=None):
        result, status = run(build_parser().parse_args(["--data-dir", str(tmp_path), "engineering", *args]))
        assert result["coverage"][0]["source"] in result["provenance"]["datasets"]
        if expected_error:
            assert status == 3 and result["data"] is None
            assert result["coverage"][0]["status"] == "unavailable"
            assert expected_error in result["warnings"][0]
        else:
            assert status == 0
        return result["data"]

    page = query("well-tests", "--api", API, "--interval", "s01", "--page-size", "1", "--page", "2")
    assert page["total_count"] == 2 and page["rows"] == tests[1:]
    assert query("sands", "--field", "gc338")["rows"][0]["match_status"] == "unresolved_play"
    assert query("chemistry", "--analyte", "h2s")["rows"][0]["evidence_text"] == "H2S below 5 ppm"
    assert query("chemistry", "--analyte", "CO2")["total_count"] == 0
    path = reports / "well_tests.parquet"
    path.write_bytes(b"x" * path.stat().st_size)
    query("well-tests", expected_error="report contents differ")
    pipeline.write_text(pipeline.read_text().replace("current", "newer"))
    query("well-tests", expected_error="releases do not match")


def test_corrections_require_applied_record_matching_release_and_value(tmp_path):
    header = {"RKB_ELEVATION": 193}
    assert well_corrections(tmp_path, API, header)["corrections"] is None
    manifest = {"schema_version": 1, "status": "success", "completed_at": "current"}
    (tmp_path / "pipeline_manifest.json").write_text(json.dumps(manifest))
    record = {
        "outcome": "applied", "key": {"API_WELL_NUMBER": API}, "id": "rkb",
        "source": {"RKB_ELEVATION": 78}, "effective": header, "dataset": "df_boreholes",
        "reason": "Survey reference", "evidence": ["FRS sam-6512756"],
    }
    task = {"published_at": "current", "corrections": [record, dict(record, outcome="conflict")]}
    (tmp_path / ".etl_state.json").write_text(json.dumps({"tasks": {"boreholes": task}}))
    assert well_corrections(tmp_path, API, header)["corrections"] is None
    manifest["outputs"] = [{"file": "df_boreholes.parquet"}]
    (tmp_path / "pipeline_manifest.json").write_text(json.dumps(manifest))
    change, = well_corrections(tmp_path, API, header)["corrections"]
    assert change["changes"]["RKB_ELEVATION"] == {"reported": 78, "effective": 193}
    assert well_corrections(tmp_path, "608114035500", header)["corrections"] == []
    assert well_corrections(tmp_path, API, record["source"])["corrections"] is None
    manifest["completed_at"] = "newer"
    (tmp_path / "pipeline_manifest.json").write_text(json.dumps(manifest))
    assert well_corrections(tmp_path, API, header)["corrections"] is None
