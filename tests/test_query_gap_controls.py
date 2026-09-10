from __future__ import annotations

import json

import pandas as pd
import pytest

from well_research_current import publication_audit
from well_research_queries import field_trajectory_comparison, trajectory_analysis
from well_research_trajectory import well_trajectory
from well_research_decom_queries import authority_search


def trajectory_files(tmp_path, first_md=100):
    pd.DataFrame([
        {"API Number": "608054000500", "MD": first_md, "TVD": 50, "Deviation Angle": 0,
         "Azimuth": 0, "easting": 1000, "northing": 2000, "Latitude": 28, "Longitude": -90},
        {"API Number": "608054000500", "MD": first_md + 100, "TVD": 150, "Deviation Angle": 0,
         "Azimuth": 0, "easting": 1010, "northing": 2000, "Latitude": 28, "Longitude": -90},
    ]).to_parquet(tmp_path / "df_azimuth.parquet")
    pd.DataFrame([{
        "API Number": "608054000500", "calc_trajectory_type": "vertical",
        "calc_max_inclination_deg": 0, "calc_max_horizontal_departure_ft": 10,
        "calc_max_dls_deg_per_100ft": 0, "metric_status": "ok", "metric_version": "v1",
    }]).to_parquet(tmp_path / "df_wellpath_metrics.parquet")


def test_trajectory_diagnostics_preserve_source_gap_and_position_difference(tmp_path):
    trajectory_files(tmp_path)
    raw = well_trajectory(tmp_path, "608054000500")
    assert [r["measured_depth_ft"] for r in raw["rows"]] == [100, 200]
    result = trajectory_analysis(tmp_path, "608054000500", min_step=100)
    assert result["summary"]["source_station_count"] == 2
    assert result["rows"][-1]["position_delta_ft"] == pytest.approx(10)
    assert result["rows"][-1]["calculated_tvd_ft"] == pytest.approx(100)
    assert result["rows"][-1]["dls_deg_per_100ft"] == pytest.approx(0)
    assert result["truncated"] is False
    assert trajectory_analysis(tmp_path, "608054000500", limit=1)["truncated"] is True
    with pytest.raises(ValueError):
        trajectory_analysis(tmp_path, "608054000500", min_step=0)


def test_field_comparison_reports_first_released_md_without_synthetic_station(tmp_path):
    trajectory_files(tmp_path)
    pd.DataFrame([{
        "API_WELL_NUMBER": "608054000500", "WELL_NAME": "Test", "WELL_NAME_SUFFIX": "ST01",
        "COMPANY_NAME": "Operator", "OPERATOR FIELD": "Test Field", "FIELD": "MC001",
        "BOTM_FLD_NAME_CD": "MC001", "WELL_TYPE_CODE": "D", "BOREHOLE_STAT_CD": "PA",
        "WATER_DEPTH": 100, "WELL_BP_ST_KICKOFF_MD": 75, "SURF_LATITUDE": 28,
        "SURF_LONGITUDE": -90,
    }]).to_parquet(tmp_path / "df_boreholes.parquet")
    pd.DataFrame(columns=[
        "FIELD_NAME_CODE", "STRUCTURE_NAME", "STRUCTURE_NUMBER", "STRUC_TYPE_CODE",
        "BUS_ASC_NAME", "COMPLEX_ID_NUM", "MAJ_STRUC_FLAG", "INSTALL_DATE",
        "REMOVAL_DATE", "MANNED_24_HR_FL", "WATER_DEPTH", "LATITUDE", "LONGITUDE",
    ]).to_parquet(tmp_path / "df_gom_structure.parquet")
    result = field_trajectory_comparison(tmp_path, ["MC001"], ["608054000500"])
    well = result["wells"][0]
    assert well["first_source_md_ft"] == 100
    assert well["trajectory_coverage"] == "starts_after_datum"
    assert well["kickoff_md_ft"] == 75
    assert [r["measured_depth_ft"] for r in well["trajectory"]] == [100, 200]
    assert result["totals"]["source_station_count"] == 2


def test_publication_audit_detects_replaced_file(tmp_path):
    path = tmp_path / "example.parquet"
    pd.DataFrame({"api": ["one"]}).to_parquet(path, index=False)
    manifest = {
        "schema_version": 1, "status": "success", "completed_at": "2026-09-10",
        "output_count": 1,
        "outputs": [{"file": path.name, "rows": 1, "bytes": path.stat().st_size, "columns": ["api"]}],
    }
    (tmp_path / "pipeline_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert publication_audit(tmp_path)["ok"]
    pd.DataFrame({"api": ["one", "two"]}).to_parquet(path, index=False)
    result = publication_audit(tmp_path)
    assert result["ok"] is False
    assert any("changed after publication" in error for error in result["errors"])


def test_exact_batch_reconciles_all_matches_not_only_current_page(tmp_path, monkeypatch):
    import well_research_current as current
    import well_research_well_context as context

    pd.DataFrame({"API well number": ["608054000500", "608054000501"]}).to_parquet(tmp_path / "search.parquet")
    source = (tmp_path / "search.parquet").as_posix()
    monkeypatch.setattr(current, "_well_projection", lambda *_: f"SELECT * FROM read_parquet('{source}')")
    monkeypatch.setattr(context, "well_data_coverage", lambda _, apis: {api: {"available_count": 1} for api in apis})
    requested = ["608054000500", "608054000501", "999999999999"]
    result = current._paged_wells(tmp_path, "", [], page=2, page_size=1,
                                  sort_by="api_well_number", sort_direction="asc", exact_api=requested)
    assert result["exact_api_batch"]["matched"] == requested[:2]
    assert result["exact_api_batch"]["not_returned"] == requested[2:]
    assert result["rows"][0]["Data coverage"]["available_count"] == 1
    empty_page = current._paged_wells(tmp_path, "", [], page=3, page_size=1,
                                     sort_by="api_well_number", sort_direction="asc", exact_api=requested)
    assert empty_page["total_count"] == 2
    assert empty_page["exact_api_batch"]["matched"] == requested[:2]


def test_authority_discovery_preserves_rue_when_other_identifiers_are_blank(tmp_path):
    row = {
        "LEASE_NUMBER": "", "ROW_NUMBER": "", "RUE_NUMBER": "RUE123",
        "LEASE_STATUS_CD": "", "BLK_MAX_WTR_DPTH": 100, "PA_ADJUSTMENT_FL": "N",
        "AREA_CODE": "MC", "BLOCK_NUMBER": "1", "UPDATED_DATE": pd.Timestamp("2026-09-10"),
    }
    for column in (
        "WELL_INST_DCOM_COUNT", "WELL_PRP_DCOM_COUNT", "PTFRM_INST_DCOM_COUNT",
        "PTFRM_PRP_DCOM_COUNT", "PTFRM_INST_SITE_CLRNCE_COUNT",
        "PTFRM_PRP_SITE_CLRNCE_COUNT", "PPL_INST_DCOM_COUNT", "PPL_PRP_DCOM_COUNT",
    ):
        row[column] = 0
    row["PPL_INST_DCOM_COUNT"] = 1
    pd.DataFrame([row]).to_parquet(tmp_path / "df_mv_decom_cost_estimates.parquet")
    pd.DataFrame([{
        "AUTH_TYPE_CODE": "LSE", "AUTH_NUMBER": "G00001",
        "P50_COST": 0, "P70_COST": 0, "P90_COST": 0, "DTR_COST": 0,
    }]).to_parquet(tmp_path / "df_mv_decom_cost_totals.parquet")
    result = authority_search(tmp_path, authority_type="RUE", scope="actionable")
    assert result["total_count"] == 1
    assert result["rows"][0]["authority"] == {"type": "RUE", "number": "RUE123"}
