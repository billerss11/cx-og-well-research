import pandas as pd
import pytest

from well_research_casing import build_apd_casing, build_casing_comparison, build_global_casing_search, build_war_casing
from well_research_config import DATASETS
from well_research_queries import casing_analysis, well_casing_page


API = "001234567890"


@pytest.fixture
def reports(tmp_path, write_parquet):
    def write(key, rows):
        write_parquet(tmp_path, DATASETS[key], rows)

    permit = dict(API_WELL_NUMBER=API, SN_APD="10", APD_STATUS_DT="2020-01-01",
                  APD_SUB_STATUS_DT="2020-01-01", PERMIT_TYPE="Initial")
    write("apd_main", [dict(permit, OPERATOR="A"), dict(permit, OPERATOR="B")])
    write("apd_casing_intervals", [dict(
        SN_APD_FK="10", SN_APD_CSG_INTV="20", CSNG_INTV_NUM=1, CSNG_INTV_TYPE_CD="C",
        CSNG_INTV_NAME="Surface", CSNG_HOLESIZE=16, CSNG_TOP_MD=0, CSNG_CEMENT_VOL=100,
        CSNG_MUD_WGT_PPG=9.2, CSNG_FRAC_GRAD_PPG=12.5,
    )])
    write("apd_casing_sections", [dict(
        SN_APD_CSNG_INTV_FK="20", CASING_SECTION_NUM=1, CASING_SIZE=12, CASING_WEIGHT=50,
        CASING_GRADE="A", CASING_SECTION_MD=1000, CASING_SECTION_TVD=950,
        CASING_BURST_PSI=2000, CASING_COLLPSE_PSI=1500, CASING_PORE_PRSS_PPG=10.2,
    )])
    report = dict(API_WELL_NUMBER=API, SN_WAR="30", WAR_START_DT="2021-01-01", WAR_END_DT="2021-01-05")
    write("war_main", [report, report])
    spec = dict(
        SN_WAR_FK="30", CSNG_INTV_TYPE_CD="C", CSNG_HOLE_SIZE=16, CASING_SIZE=12,
        CASING_WEIGHT=50, CASING_GRADE="A", CSNG_CEMENT_VOL=50, CSNG_LINER_TEST_PRSS=1000,
        CSNG_SHOE_TEST_PRSS=800,
    )
    weights = [(1, 50), (1, 50), (2, 55), (2, 60), (3, 65)]
    write("war_tubular", [
        dict(spec, SN_WAR_CSNG_INTV=interval, CASING_WEIGHT=weight) for interval, weight in weights
    ])
    write("war_tubular_prop", [dict(
        SN_WAR_FK="30", SN_WAR_CSNG_INTV_FK=interval,
        CSNG_SETTING_TOP_MD=top, CSNG_SETTING_BOTM_MD=bottom, COMMENTS=comment,
    ) for interval, top, bottom, comment in [
        ("1", 0, 500, "first"), ("1", 0, 500, "copy"), ("1", 500, 1000, "second"),
        ("2", 1000, 2000, "first"), ("2", 2000, 3000, "second"),
    ]])
    return tmp_path


def test_war_analysis_preserves_identifiable_depths_and_flags_ambiguous_pairs(reports):
    report = casing_analysis(reports, API, "war", 1)
    assert report["summary"]["string_count"] == 5
    assert report["summary"]["maximum_depth"] == 1000
    assert report["summary"]["total_cement_volume_source"] == 150
    assert [(row["casing_weight_source"], row["top_depth"], row["bottom_depth"], row["ambiguous_depth"])
            for row in report["rows"]] == [
        (50, 0, 500, False), (50, 500, 1000, False),
        (55, None, None, True), (60, None, None, True), (65, None, None, False),
    ]
    assert report["validation"]["problems"] == [
        {"row_index": 2, "issues": ["ambiguous_depth_match"]},
        {"row_index": 3, "issues": ["ambiguous_depth_match"]},
        {"row_index": 4, "issues": ["missing_top_depth", "missing_bottom_depth"]},
    ]


def test_apd_analysis_counts_sections_once_for_duplicate_permit_headers(reports):
    report = casing_analysis(reports, API, "apd", 1)
    assert report["record_id"] == "10"
    assert report["summary"]["string_count"] == 1
    assert report["rows"][0]["bottom_depth"] == 1000
    page = well_casing_page(reports, API, 1, 10)
    assert page["total_count"] == 1
    assert page["rows"][0]["permit_id"] == report["record_id"]


def test_dossier_and_global_search_preserve_report_rows(reports):
    permits = pd.read_parquet(reports / DATASETS["apd_main"])
    reports_frame = pd.read_parquet(reports / DATASETS["war_main"])
    comparison = build_casing_comparison(
        build_apd_casing(reports, permits), build_war_casing(reports, reports_frame), limit=10,
    )
    assert (comparison["apd_records"], comparison["war_records"]) == (1, 5)
    assert comparison["differences"]["war_max_depth_ft"] == 1000
    assert sum(row["ambiguous_depth"] for row in comparison["latest_war_sample"]) == 2

    search = build_global_casing_search(reports, [12], "war", "all", 0.01, API, True, 10)
    well, = search["wells"]
    assert well["record_count"] == 5
    assert well["max_depth_ft"] == 1000
    assert sum(row["ambiguous_depth"] for row in well["sample"]) == 2


def test_war_depth_keeps_both_boundary_rows_and_test_pressure_names(reports):
    from cx_og_research import build_parser, run

    args = build_parser().parse_args([
        "--data-dir", str(reports), "well", "casing-at-depth", API,
        "--source", "war", "--units", "meters", "--md", "152.4",
    ])
    result, status = run(args)
    assert status == 0
    data = result["data"]
    assert data["active_count"] == 2 and len(data["excluded"]) == 3
    assert data["survey_status"] == "missing_survey"
    row = data["active_rows"][0]
    assert row["liner_test_pressure_psi"] == 1000 and row["shoe_test_pressure_psi"] == 800
    assert "burst_psi" not in row and "collapse_psi" not in row


def test_casing_tvd_uses_desktop_survey_stations_and_snaps_metric_endpoint(reports, write_parquet):
    from cx_og_research import build_parser, run

    write_parquet(reports, DATASETS["azimuth"], [
        {"API Number": API, "MD": 0.0, "TVD": 0.0, "easting": 1.0, "northing": 1.0},
        {"API Number": API, "MD": 1.0, "TVD": 0.5, "easting": None, "northing": 2.0},
        {"API Number": API, "MD": 2.0, "TVD": 1.7, "easting": 3.0, "northing": 3.0},
    ])
    command = ["--data-dir", str(reports), "well", "casing-at-depth", API, "--source", "apd"]
    result, status = run(build_parser().parse_args([*command, "--md", "1"]))
    assert status == 0
    assert result["data"]["tvd"] == pytest.approx(0.85)
    result, status = run(build_parser().parse_args([
        *command, "--units", "meters", "--tvd", str(1.7 * 0.3048),
    ]))
    assert status == 0
    assert result["data"]["survey_status"] == "station"
    assert result["data"]["md"] == pytest.approx(2 * 0.3048)
