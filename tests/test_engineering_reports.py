import hashlib
import json
from datetime import date

import pytest

from cx_og_research import build_parser, run
from well_research_current import well_corrections
from well_research_engineering import _metric_rows

from test_reports_numerical import publish, query


API = "608114035501"


def test_platform_output_preset_and_annual_use_published_rows(tmp_path, write_parquet):
    base = {
        "complex_id": "100", "structure_number": "1", "producing_wells": 3, "oil_bpd": 100.0,
        "gas_mcfpd": 50.0, "water_cut": 0.5, "water_cut_change": 0.1, "chronology_status": "no_conflict",
    }
    publish(tmp_path, write_parquet, {"platform_output": (1, [
        dict(base, month=date(2024, 1, 1), water_cut_change=None),
        dict(base, month=date(2024, 2, 1)),
        dict(base, month=date(2024, 3, 1)),
        dict(base, month=date(2024, 3, 1), structure_number="2"),
    ])})
    result = query(tmp_path, "platform-output", "--preset", "--metric", "--page-size", "1")
    data = result["data"]
    assert data["rows"][0]["structure_number"] == "1"
    assert data["total_count"] == 3
    assert data["annual"] == [{"year": 2024, "quantity": 2}]
    assert data["summary"]["continuous_platform_months"] == 3
    assert data["rows"][0]["water_cut_change"] == 0.1
    description = query(tmp_path, "describe", "platform-output")["data"]
    assert description["units"]["water_cut_change"] == "fraction"
    assert description["column_labels"]["water_cut_change"] == ["Water cut change", "含水率环比变化"]
    assert data["metric"]["rows"][0]["values"] == pytest.approx({
        "oil_m3_per_day": 15.8987294928, "gas_m3_per_day": 1415.8423296,
        "water_cut_pct": 50, "water_cut_change_pct_points": 10,
    })


def test_recent_report_metric_units_keep_absolute_pressure_and_changes_separate():
    source = {
        "pressure_psia": 1000.0, "pressure_change_psi": -100.0, "station_gradient_psi_ft": 0.5,
        "cement_difference_ft3": 100.0, "oil_bbl_per_100ft": 100.0, "flare_vent_share": 0.01,
    }
    metric = _metric_rows({"columns": dict.fromkeys(source, "number"), "rows": [source]})
    assert metric["source_columns"]["pressure_psia"]["unit"] == "kPa(a)"
    assert metric["source_columns"]["pressure_change_psi"]["unit"] == "kPa"
    assert metric["rows"][0]["values"] == pytest.approx({
        "pressure_kpa_abs": 6894.757293168, "pressure_change_kpa": -689.4757293168,
        "station_gradient_kpa_m": 11.310296044, "cement_difference_m3": 2.8316846592,
        "oil_m3_per_100m": 52.161186, "flare_vent_share_pct": 1.0,
    })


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
