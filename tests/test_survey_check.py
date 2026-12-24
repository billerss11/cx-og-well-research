import pandas as pd
import pytest

from well_research_queries import trajectory_analysis


API = "608074064100"


@pytest.fixture
def surveys(tmp_path):
    header = pd.DataFrame([{
        "API_WELL_NUMBER": API, "REGION_CODE": "G", "BH_TOTAL_MD": 200.0,
        "WELL_BORE_TVD": 180.0, "RKB_ELEVATION": 50.0, "WELL_TD_SS": 130.0,
    }])
    az = pd.DataFrame({
        "API Number": API, "MD": [0.0, 100.0, 200.0], "TVD": [0.0, 90.0, 180.5],
        "Deviation Angle": [0.0, None, 0.0], "Azimuth": 0.0,
        "Longitude": -90.0000005, "Latitude": 27.1, "easting": 0, "northing": 0,
        "Longitude_WGS84": -90.0001, "Latitude_WGS84": 27.1002,
    })
    points = az[["API Number", "MD", "TVD", "Latitude", "Longitude"]].rename(
        columns={"MD": "Survey Point MD", "TVD": "Survey Point TVD"})
    points["Survey Point TVD"] = points["Survey Point TVD"].round()
    points["Longitude"] = -90.0
    for key, frame in (("boreholes", header), ("azimuth", az), ("points", points)):
        frame.to_parquet(tmp_path / f"df_{key}.parquet", index=False)
    return tmp_path


def check(path):
    return trajectory_analysis(path, API, min_step=300, limit=1)["survey_check"]


def test_full_survey_order_and_signed_deltas_survive_preview(surveys):
    result = trajectory_analysis(surveys, API, min_step=300, limit=1)
    assert len(result["rows"]) == 1 and result["row_count"] == 2
    assert result["rows"][0]["longitude"] == -90.0001
    screen = result["survey_check"]
    assert (screen["status"], screen["display_level"]) == ("screened", "strict")
    assert screen["azimuth_station_count"] == screen["points_station_count"] == 3
    assert screen["mismatched_station_count"] == 0
    assert screen["max_paired_longitude_difference_deg"] == pytest.approx(0.0000005)
    assert screen["max_paired_tvd_difference_ft"] == screen["end_tvd_delta_ft"] == 0.5
    assert screen["end_md_delta_ft"] == screen["points_end_tvd_delta_ft"] == 0
    assert screen["warnings"] == []


@pytest.mark.parametrize(("key", "changes", "status", "level"), [
    ("boreholes", {"BH_TOTAL_MD": 200.5, "WELL_BORE_TVD": 190.5, "WELL_TD_SS": 140.5}, "end_depth", "estimated"),
    ("boreholes", {"BH_TOTAL_MD": 199.49}, "end_depth", "relative"),
    ("boreholes", {"WELL_TD_SS": 129.5}, "header", "relative"),
    ("points", {"Survey Point MD": [0, 0, 200]}, "station_mismatch", "relative"),
    ("points", {"Latitude": [27.1, 27.1001, 27.1]}, "station_mismatch", "relative"),
    ("azimuth", {"TVD": [0, 90, None]}, "station_mismatch", "relative"),
])
def test_screen_thresholds_and_mismatch(surveys, key, changes, status, level):
    path = surveys / f"df_{key}.parquet"
    pd.read_parquet(path).assign(**changes).to_parquet(path, index=False)
    screen = check(surveys)
    assert (screen["status"], screen["display_level"]) == (status, level)
    if level == "estimated":
        assert screen["end_md_delta_ft"] == -0.5
        assert screen["end_tvd_delta_ft"] == -10
    if key == "azimuth":
        assert screen["end_tvd_delta_ft"] is None


def test_reordered_or_missing_stations_do_not_silently_align(surveys):
    path = surveys / "df_points.parquet"
    points = pd.read_parquet(path).iloc[[2, 1, 0]]
    points.to_parquet(path, index=False)
    screen = check(surveys)
    assert (screen["status"], screen["mismatched_station_count"]) == ("station_mismatch", 2)
    assert screen["points_end_md_ft"] == 200 and screen["points_end_tvd_ft"] == 180
    points.iloc[1:].to_parquet(path, index=False)
    screen = check(surveys)
    assert screen["points_station_count"] == 2 and screen["mismatched_station_count"] == 3


def test_inconsistent_path_and_empty_or_single_station(surveys):
    path = surveys / "df_azimuth.parquet"
    az = pd.read_parquet(path)
    pt_path = surveys / "df_points.parquet"
    az.loc[1, "TVD"] = 100.3
    points = pd.read_parquet(pt_path)
    points.loc[1, "Survey Point TVD"] = 100
    points.to_parquet(pt_path, index=False)
    az.to_parquet(path, index=False)
    assert check(surveys)["status"] == "invalid_path"
    for count, status in ((1, "single_station"), (0, "no_survey")):
        az.iloc[:count].to_parquet(path, index=False)
        assert check(surveys)["status"] == status


def test_partial_sources_preserve_available_endpoint_evidence(surveys):
    header = surveys / "df_boreholes.parquet"
    pd.read_parquet(header).drop(columns="RKB_ELEVATION").to_parquet(header, index=False)
    screen = check(surveys)
    assert screen["status"] == "unavailable" and "RKB_ELEVATION" in str(screen["warnings"])
    assert screen["end_tvd_delta_ft"] == 0.5
    assert screen["header_rkb_elevation_ft"] is None
    (surveys / "df_azimuth.parquet").unlink()
    result = trajectory_analysis(surveys, API)
    screen = result["survey_check"]
    assert result["rows"] == [] and screen["display_level"] == "relative"
    assert screen["azimuth_station_count"] is None and screen["points_station_count"] == 3
    assert screen["points_end_tvd_delta_ft"] == 0 and screen["end_tvd_delta_ft"] is None
    assert screen["mismatched_station_count"] is None


def test_missing_diagnostic_and_comparison_columns_are_distinct(surveys):
    path = surveys / "df_azimuth.parquet"
    pd.read_parquet(path).drop(columns="Azimuth").to_parquet(path, index=False)
    result = trajectory_analysis(surveys, API)
    assert result["survey_check"]["status"] == "screened"
    assert result["rows"] == [] and "Azimuth" in result["warnings"][0]
    path = surveys / "df_points.parquet"
    pd.read_parquet(path).drop(columns="Latitude").to_parquet(path, index=False)
    screen = check(surveys)
    assert screen["status"] == "unavailable"
    assert screen["mismatched_station_count"] is None
    assert screen["end_md_delta_ft"] == 0
