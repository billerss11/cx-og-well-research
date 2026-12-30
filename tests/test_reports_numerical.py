import hashlib
import json
from datetime import date

import pytest

from cx_og_research import build_parser, run
from well_research_engineering import report_status


API_A = "608114035500"
API_B = "608114035501"
API_C = "608114035502"


def publish(data_dir, write_parquet, reports, receipts=None):
    root = data_dir / "app_ready"
    version = root / "versions" / "test"
    report_dir = version / "engineering"
    report_dir.mkdir(parents=True)
    pipeline = json.dumps({"schema_version": 1, "status": "success", "completed_at": "current", "outputs": []})
    (data_dir / "pipeline_manifest.json").write_text(pipeline, encoding="utf-8")
    outputs = []
    for topic, (definition, rows) in reports.items():
        name = topic + ".parquet"
        write_parquet(report_dir, name, rows)
        raw = (report_dir / name).read_bytes()
        output = {"file": "engineering/" + name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        if definition is not None:
            output["definition_version"] = definition
        outputs.append(output)
    manifest = json.dumps({
        "schema_version": 1, "outputs": outputs, "geology_sources": receipts or {},
        "source_pipeline_manifest": {"sha256": hashlib.sha256(pipeline.encode()).hexdigest()},
    }).encode()
    (version / "manifest.json").write_bytes(manifest)
    (root / "current.json").write_text(json.dumps({
        "schema_version": 1, "version_dir": "versions/test",
        "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
    }), encoding="utf-8")


def query(data_dir, *args, exit_code=0):
    result, code = run(build_parser().parse_args(["--data-dir", str(data_dir), "engineering", *args]))
    assert code == exit_code, result["warnings"]
    return result


def test_current_definition_diagnostics_and_numerical_breakdown(tmp_path, write_parquet):
    missing = report_status(tmp_path)
    assert missing["available_count"] == 0 and missing["total_count"] == 50
    assert missing["publication"]["status"] == "unavailable"
    base = {
        "api": API_A, "phase": "drilling", "equipment_code": "BOP", "event_date": date(2024, 1, 1),
        "bore_in": 18.75, "working_rating_psi": 15000, "wellhead_rating_psi": 20000,
        "annular_rating_psi": 10000, "ram_test_psi": 14000, "annular_test_psi": 9000,
    }
    publish(tmp_path, write_parquet, {
        "pressure_control": (2, [
            dict(base, event_type="apd_interval"),
            dict(base, event_type="war_test", ram_test_psi=16000),
            dict(base, api=API_B, event_type="apm_preventer", event_date=date(2025, 1, 1), phase="workover"),
        ]),
        "reconciliation": (1, [{"month": date(2024, 1, 1), "comparison_status": "agrees"}]),
    })
    data = query(tmp_path, "pressure-control", "--api", API_A, "--phase", "DRILLING", "--page-size", "1")
    assert data["data"]["total_count"] == 2
    assert data["data"]["definition_version"] == 2
    assert data["data"]["summary"] == {"wells": 1, "filed_records": 1, "war_test_records": 1}
    assert data["data"]["annual"] == [{"year": 2024, "quantity": 2}]
    assert data["data"]["phase_summary"][0]["max_ram_test_psi"] == 16000
    assert "WAR data-dictionary range" in data["warnings"][0]
    multiwell = query(tmp_path, "pressure-control")
    assert multiwell["data"]["phase_summary"] is None
    assert "WAR data-dictionary range" in multiwell["warnings"][0]
    annual = query(tmp_path, "annual", "pressure-control", "--filter", "event_date:gte:2025-01-01")["data"]
    assert annual["rows"] == [{"year": 2025, "quantity": 1}]
    description = query(tmp_path, "describe", "pressure-control", "--query", "ram test")
    assert len(description["coverage"]) == 1
    options = description["data"]
    assert options["columns"]["event_date"] == "date"
    assert "ram_test_psi" in options["column_labels"]
    assert "gte" in options["filter_operators"]["date"]
    assert options["units"]["ram_test_psi"] == "psi"
    assert options["choices"]["phase"] == ["drilling", "workover"]
    status = report_status(tmp_path)
    assert status["available_count"] == 1
    rows = {row["topic"]: row for row in status["reports"]}
    assert rows["reconciliation"]["status"] == "unavailable"
    assert rows["reconciliation"]["definition_version"] == 1
    assert "unsupported report definition v1" in rows["reconciliation"]["reason"]


def test_paired_api_lookup_and_geology_receipt(tmp_path, write_parquet):
    row = {
        "field": "GC338", "sand_id": 100, "api_a": API_A, "api_b": API_B, "gap_psi": 1200,
        "well_apis": ", ".join((API_A, API_B)),
    }
    publish(tmp_path, write_parquet, {
        "sand_pressure": (2, [
            row,
            dict(row, sand_id=101, api_b=API_C, gap_psi=1300, well_apis=", ".join((API_A, API_C))),
        ]),
        "well_lookup": (None, [{
            "API_WELL_NUMBER": API_B, "WELL_NAME": "Example Well", "WELL_NAME_SUFFIX": "1",
            "BOTM_FLD_NAME_CD": "GC338", "OPERATOR FIELD": "Example field",
        }]),
        "sand_water": (1, [{"month": date(2024, 1, 1), "reversed": False}]),
    }, {"atlas_2024": {"status": "retained", "edition": "2024", "warning": "Refresh retained the prior copy"}})
    assert query(tmp_path, "sand-pressure", "--api", API_A)["data"]["total_count"] == 2
    result = query(tmp_path, "sand-pressure", "--pair", API_B, API_A, "--preset")
    assert result["data"]["total_count"] == 1
    assert result["data"]["rows"][0]["gap_psi"] == 1200
    assert result["data"]["source_releases"][0]["status"] == "retained"
    assert result["warnings"] == ["Refresh retained the prior copy"]
    suggestion = query(tmp_path, "suggestions", "sand-pressure", "Example Well", "--wells-only")
    assert suggestion["data"]["rows"][0]["value"] == API_B
    assert suggestion["coverage"][1]["source"].endswith("engineering/well_lookup.parquet")
    result = query(tmp_path, "sand-pressure", "--query", "Example Well")
    assert result["data"]["total_count"] == 1
    missing = query(tmp_path, "sands", exit_code=3)
    assert missing["data"] is None
    assert "BOEM 2024 Sands Atlas" in missing["provenance"]["source_family"]
    assert missing["provenance"]["source_releases"][0]["status"] == "retained"


def test_chemistry_threshold_keeps_indeterminate_values_in_review(tmp_path, write_parquet):
    base = {
        "api": API_A, "analyte": "H2S", "unit": "ppm", "source_type": "WAR",
        "source_id": "-205711", "source_date": date(2016, 1, 1), "is_uncertain": False,
    }
    publish(tmp_path, write_parquet, {
        "chemistry": (1, [
            dict(base, qualifier="equal", value=18.0, value_high=None),
            dict(base, qualifier="less_than", value=20.0, value_high=None),
            dict(base, qualifier="less_than", value=10.0, value_high=None),
            dict(base, qualifier="equal", value=20.0, value_high=None, unit="ppb"),
        ]),
    })
    args = ("chemistry", "--analyte", "H2S", "--unit", "ppm", "--filter", "value:gte:10")
    matches = query(tmp_path, *args)["data"]
    review = query(tmp_path, *args, "--chemistry-review")["data"]
    assert [row["qualifier"] for row in matches["rows"]] == ["equal"]
    assert [row["qualifier"] for row in review["rows"]] == ["less_than"]
    assert review["rows"][0]["value"] == 20.0
    assert matches["threshold_counts"] == review["threshold_counts"] == {"matches": 1, "review": 1}
    assert matches["row_details"][0]["timeline_event_id"] == "WAR:-205711"


def test_discover_by_bilingual_column_and_convert_source_rows(tmp_path):
    from well_research_engineering import _metric_rows
    for term in ["permeability", "渗透率"]:
        data = query(tmp_path, "list", "--query", term)["data"]
        assert data["matching_count"] == 2 and data["matching_available"] == 0
        assert {row["topic"] for row in data["reports"]} == {"sands", "sand-performance"}
        assert all("permeability_md" in row["matched_columns"] for row in data["reports"])
    for term in ["Sand assignments by completion period", "Dated sand assignments"]:
        data = query(tmp_path, "list", "--query", term)["data"]
        assert [row["topic"] for row in data["reports"]] == ["sand-periods"]
        assert data["reports"][0]["title"] == "Sand assignments by completion period"
    source = {"top_md_ft": 10, "cut_1a": 0.45, "gap_psi": 100, "gas_mcf_per_day": 2,
              "working_rating_psi": 15000, "pressure_gradient_psi_ft": 0.55}
    converted = _metric_rows({"columns": dict.fromkeys(source, "number"), "rows": [source]})
    row = converted["rows"][0]["values"]
    assert row == pytest.approx({"top_md_m": 3.048, "cut_1a_pct": 45, "gap_kpa": 689.4757293168,
                                "gas_m3_per_day": 56.633693184,
                                "pressure_gradient_kpa_m": 0.55 * 6.894757293168 / 0.3048})
    assert source["cut_1a"] == 0.45
