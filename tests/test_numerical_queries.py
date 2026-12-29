"""Numerical contract tests with no desktop installation or external data."""
import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from cx_og_research import _markdown, _selection_apis, build_parser, run
from well_research_depth import _closest, _survey_depth
from well_research_history import change
from well_research_msl import COORDINATE_VERSION

API = "001234567890"


def execute(folder, args):
    parsed = build_parser().parse_args(["--data-dir", str(folder), *args])
    result, status = run(parsed)
    assert status == 0
    json.dumps(result, allow_nan=False)
    return result


def test_segment_minimum_and_repeated_points():
    a = np.array([[0., 0., 0., 1.], [8., 0., 0., 9.]])
    b = np.array([[3., -4., 2., 10.], [3., 6., 2., 20.]])
    left, right = _closest(a, b)
    np.testing.assert_allclose(left, [3, 0, 0, 4])
    np.testing.assert_allclose(right, [3, 0, 2, 14])
    point, edge = _closest(a[[0, 0]], b)
    np.testing.assert_allclose(point, [0, 0, 0, 1])
    np.testing.assert_allclose(edge, right)
    first, second = _closest(a, a)
    np.testing.assert_allclose(first, second)


def test_station_interpolation_no_extrapolation_and_ambiguous_tvd():
    stations = [(10, 8), (20, 10), (30, 10)]
    assert _survey_depth(None, 9, stations) == (None, None, "ambiguous_tvd")
    assert _survey_depth(5, None, stations) == (5, None, "outside_survey")
    assert _survey_depth(15, None, stations) == (15, 9, "interpolated")
    assert _survey_depth(None, 9, stations[:2]) == (15, 9, "interpolated")


def test_history_distinguishes_missing_and_zero(tmp_path):
    frame = pd.DataFrame([dict(API_WELL_NUMBER=API, WELL_NAME="A", REGION_CODE="G",
                               SURF_LONGITUDE_WGS84=-90, SURF_LATITUDE_WGS84=27)])
    frame.attrs["coordinate_version"] = COORDINATE_VERSION
    frame.to_parquet(tmp_path / "df_boreholes.parquet")
    pd.DataFrame({
        "Api Well Number": [API, API], "Production Date": [date(2020, 1, 1), date(2020, 2, 1)],
        "Monthly Oil Volume": [10, 0], "Monthly Gas Volume": [2, None], "Monthly Water Volume": [1, 2],
    }).to_parquet(tmp_path / "df_gom_production.parquet")
    result = execute(tmp_path, ["history", "compare", "production", "2020-01", "2020-02"])
    data = result["data"]
    assert data["changes"]["oil_bbl"]["percent"] == -100
    assert data["rows"][0]["gas_mcf"]["difference"] is None
    assert change(0, 10)["percent"] is None
    assert "## Coverage" in _markdown(result)
    data = execute(tmp_path, ["history", "active", "2020", "--layer", "wells"])["data"]
    assert data["month"] == "2020-02" and data["summary"]["producing_wells"] == 0


def test_cumulative_batch_keeps_opening_balance_and_missing_months(tmp_path):
    wells = pd.DataFrame([dict(API_WELL_NUMBER=API, WELL_NAME="A", REGION_CODE="G",
                               SURF_LONGITUDE_WGS84=-90, SURF_LATITUDE_WGS84=27)])
    wells.attrs["coordinate_version"] = COORDINATE_VERSION
    wells.to_parquet(tmp_path / "df_boreholes.parquet")
    pd.DataFrame({
        "Api Well Number": [API] * 3, "Production Date": [date(2019, 12, 1), date(2020, 1, 1), date(2020, 3, 1)],
        "Monthly Oil Volume": [10, 0, 3], "Monthly Gas Volume": [2, None, 4], "Monthly Water Volume": [None, 2, 1],
    }).to_parquet(tmp_path / "df_gom_production.parquet")
    selection = ["--grid-km", "10", "--product", "gas_mcf"]
    request = ["history", "batch", "production", "2020-01", "2020-02", "2020-03", "--cumulative", *selection]
    data = execute(tmp_path, request)["data"]
    for frame, latest, expected in zip(data["frames"], ["2020-01", "2020-01", "2020-03"], [2, 2, 6], strict=True):
        individual = execute(tmp_path, ["history", "cumulative", "production", frame["period"], *selection])["data"]
        assert data["version"] == individual["version"]
        assert frame == {key: individual[key] for key in frame}
        assert frame["rows"][0]["last_reported_month"] == latest
        assert frame["grid"]["cells"][0]["value"] == expected
    with pytest.raises(ValueError, match="consecutive"):
        execute(tmp_path, ["history", "batch", "production", "2020-01", "2020-03"])


def test_selection_refuses_truncation_empty_and_bad_ids(tmp_path):
    path = tmp_path / "wells.json"
    for item in ([], [123456789012], {"data": {"total_count": 2, "rows": [{"api": API}]}}):
        path.write_text(json.dumps(item))
        with pytest.raises(ValueError):
            _selection_apis(path)
    path.write_text(json.dumps({"data": {"selected_apis": [API, API], "rows": []}}))
    assert _selection_apis(path) == [API]


def test_scan_identifiers_are_series_specific(tmp_path):
    raw = tmp_path / "unzipped" / "ScannedDocsRawData"
    raw.mkdir(parents=True)
    (raw / "scan_plans.txt").write_text(
        "DOC_ID,REGION,LEASE_NUMBER,AREA_BLOCK,CONTROL_NUMBER,DOC_TYPE,DATE_RECEIVED,DOC_PAGES,DOC_FILESIZE\n"
        "43,Gulf of America,G11111,MC 1,S-008072/EP-1,EP,1/25/2022,7,123\n"
        "44,Gulf of Mexico,G11111,MC 1,S-80725,EP,1/25/2022,8,456\n"
    )
    result = execute(tmp_path, ["scans", "search", "--plan", "S-8072"])
    assert result["data"]["total_count"] == 1
    row = result["data"]["rows"][0]
    assert (row["series"], row["document_id"], row["pages"]) == ("PLANS", "43", 7)
    assert "path" not in row and row["available"] is None
    matched = execute(tmp_path, ["scans", "search", "--query", "PLANS_43.pdf"])
    assert matched["data"]["rows"] == [row]


def test_indicators_apply_geometry_before_statistics_and_keep_all_matching_ids(tmp_path):
    rows = [dict(API_WELL_NUMBER=api, REGION_CODE="G", WELL_NAME="B1", FIELD="GC001", BOTM_FLD_NAME_CD="GC001",
                 COMPANY_NAME="Example", BOREHOLE_STAT_CD="TA", BOREHOLE_STAT_DT=date(2000, 1, 1),
                 WATER_DEPTH=depth, RKB_ELEVATION=35, BH_TOTAL_MD=6000, WELL_BORE_TVD=5900,
                 UNDWTR_COMP_STUB="unknown", SURF_AREA_CODE="GC", BOTM_AREA_CODE="GC",
                 SURF_BLOCK_NUMBER="001", BOTM_BLOCK_NUMBER="001", SURF_LONGITUDE=-90, SURF_LATITUDE=27,
                 SURF_LONGITUDE_WGS84=-90, SURF_LATITUDE_WGS84=27,
                 BOTM_LONGITUDE_WGS84=lon, BOTM_LATITUDE_WGS84=27)
            for api, depth, lon in [(API, 100, -91), ("001234567891", 200, -91), ("001234567892", 600, -90)]]
    frame = pd.DataFrame(rows)
    frame.attrs["coordinate_version"] = COORDINATE_VERSION
    frame.to_parquet(tmp_path / "df_boreholes.parquet")
    request = ["wells", "indicators", "--metric", "water_depth_ft", "--center", "-91", "27",
               "--radius-m", "500", "--page-size", "1"]
    data = execute(tmp_path, [*request, "--geometry", "bottom"])["data"]
    assert data["population"] == data["matching"] == 2
    assert len(data["rows"]) == 1 and data["mean"] == 150
    assert data["selected_apis"] == [API, "001234567891"]
    grid = execute(tmp_path, [*request, "--geometry", "bottom", "--grid-km", "10"])["data"]["grid"]
    assert grid["cells"] == [{"id": "C0R0", "column": 0, "row": 0, "records": 2,
                              "known": 2, "value": 150, "band": 0}]
    with pytest.raises(ValueError, match="supports these statistics"):
        execute(tmp_path, [*request, "--grid-km", "10", "--statistic", "sum"])
    assert execute(tmp_path, request)["data"]["total_count"] == 0
    costs = execute(tmp_path, ["wells", "indicators", "--metric", "abandonment_cost_usd",
                               "--api", API, "--api", "999999999999"])["data"]
    assert costs["selection_coverage"] == {"requested": 2, "eligible": 1, "matching": 1,
                                            "with_estimate": 0, "not_returned": ["999999999999"]}


def test_field_context_prefers_appendix_and_distinguishes_missing_inventory(tmp_path):
    from well_research_field_leases import _links, _match

    appendix = tmp_path / "appendadelimit.txt"
    appendix.write_text("AC,004,A,G01\nAC,4,A,G01\nAC,005,A,G03\nAC,006,A,G04\n")
    fields = ["A", "B"]
    bottom = [{"field_code": code, "lease": "G02", "area": "AC", "block": "05"} for code in fields]
    links, listed = _links(appendix, fields, bottom)
    assert listed == {"A"} and len(links["A"]) == 3
    data = _match(fields, links, listed, {"G01": {"current_area": 500}}, {("AC", "5"): {}})
    assert data["counts"]["matched_relationships"] == 3
    assert data["counts"]["missing_relationships"] == 1
    assert data["fallback_blocks"] == [{"field_codes": ["A", "B"]}]
    assert data["active_leases"][0]["current_area"] == 500
    assert data["fields"][1]["relationship_source"] == "Borehole bottom location fallback"
    unknown = _match(fields, links, listed, None, {("AC", "5"): {}})
    assert unknown["counts"]["unknown_relationships"] == 4
    assert unknown["counts"]["active_lease_polygons"] is None
    assert not unknown["fallback_blocks"]


def test_manual_instruction_is_not_independent_evidence():
    from well_research_current import correction_detail

    record = {"reason": "manual edit", "id": "rkb", "evidence": ["Direct instruction: manual edit", "WAR 20"]}
    assert correction_detail(record) == {"id": "rkb", "reason": "Manual correction", "evidence": ["WAR 20"]}


def test_unresolved_approval_does_not_report_group_as_asset(tmp_path, write_parquet):
    write_parquet(tmp_path, "df_asset_approval_events.parquet", [
        {"asset_type": "unresolved", "asset_identifier": "group", "event_date": "2025-02-03",
         "approval_group_id": "group", "approval_event_id": "event", "source_row_number": 7},
    ])
    data = execute(tmp_path, ["approvals", "search", "--asset-type", "unresolved"])["data"]
    assert data["total_count"] == 1
    assert data["matching_asset_count"] == 0
    assert data["rows"][0]["asset_count"] == 0
    assert data["rows"][0]["assets"][0]["asset_identifier"] is None
    assert execute(tmp_path, ["approvals", "search", "--asset-identifier", "group"])["data"]["total_count"] == 0
    assert data["rows"][0]["approval_group_id"] == "group"
