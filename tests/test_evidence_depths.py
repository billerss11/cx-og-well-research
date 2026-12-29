from __future__ import annotations

import math

import pandas as pd
import pytest

from cx_og_research import build_parser, run
from well_research_config import DATASETS
from well_research_evidence_depths import _position_at_depth


API = "177000000001"


def _query(data_dir, *options):
    return run(build_parser().parse_args(["--data-dir", str(data_dir), "well", "evidence-depths", API, *options]))


def _station(md, inc=0, tvd=49, azi=90, api=API):
    return {"API Number": api, "MD": md, "TVD": tvd, "Deviation Angle": inc, "Azimuth": azi}


def test_evidence_depths_uses_minimum_curvature_and_keeps_off_grid_evidence(tmp_path, write_parquet):
    write_parquet(tmp_path, DATASETS["azimuth"], [
        _station(150, inc=90), _station(50), _station(0, api="177000000002"),
    ])
    bhp = dict.fromkeys((
        "FIELD_NAME_CODE", "LEASE_NUMBER", "RESERVOIR_NAME", "SI_TIME", "BHTST_TEMP",
        "BHTST_SI_PRSS", "BHTST_TVD", "BHTST_PRESSURE", "REMARK", "REGION_CODE",
    ))
    write_parquet(tmp_path, DATASETS["bhp"], [
        dict(bhp, API_WELL_NUMBER=API, COMPLETION_NAME="A", BHTST_MD=100, BHTST_DATE="2020-01-01"),
        dict(bhp, API_WELL_NUMBER=API, COMPLETION_NAME="B", BHTST_MD=151, BHTST_DATE="2020-01-02"),
        dict(bhp, API_WELL_NUMBER=API, COMPLETION_NAME="C", BHTST_MD=None, BHTST_DATE="2020-01-03"),
    ])

    with pd.option_context("mode.copy_on_write", True):
        envelope, status = _query(tmp_path)
    data = envelope["data"]
    assert status == 0
    assert envelope["command"] == "well.evidence-depths"
    assert data["status"] == "ok"
    assert data["source_station_count"] == 2
    assert "inspection" not in data
    assert data["tvd_reference"] == "source_first_station"
    assert data["evidence_group_counts"]["bhp_surveys"] == 3
    assert data["evidence_group_counts"]["geological_markers"] is None
    assert data["outside_evidence_depth_count"] == 1
    assert [tie["status"] for tie in data["evidence_ties"]] == ["tied", "outside_survey"]
    assert data["evidence_ties"][0]["source_record"]["completion_name"] == "A"
    rows = {row["measured_depth_ft"]: row for row in data["rows"]}
    assert list(rows) == [50, 70, 90, 100, 110, 130, 150]
    radius = 200 / math.pi
    assert rows[100]["tvd_ft"] == pytest.approx(49 + radius * math.sin(math.pi / 4))
    assert rows[100]["easting_offset_ft"] == pytest.approx(radius * (1 - math.cos(math.pi / 4)))
    assert rows[100]["northing_offset_ft"] == pytest.approx(0, abs=1e-10)
    assert set(rows[100]) == {
        "measured_depth_ft", "tvd_ft", "easting_offset_ft", "northing_offset_ft",
        "inclination_deg", "azimuth_deg",
    }


@pytest.mark.parametrize("stations", [[], [_station(50)], [_station(50), _station(50)]])
def test_evidence_depths_returns_unavailable_for_missing_or_invalid_survey(tmp_path, write_parquet, stations):
    if stations:
        write_parquet(tmp_path, DATASETS["azimuth"], stations)
    envelope, status = _query(tmp_path, "--md", "50")
    assert status == 0
    assert envelope["data"]["status"] == "unavailable"
    assert envelope["data"]["rows"] == []
    assert envelope["data"]["warnings"]
    assert envelope["data"]["inspection"] == {
        "measured_depth_ft": 50, "status": "survey_unavailable", "station": None, "matches": [],
    }


def test_linked_depth_inspection_preserves_clipped_and_overlapping_records(tmp_path, write_parquet):
    write_parquet(tmp_path, DATASETS["azimuth"], [_station(50), _station(150)])
    write_parquet(tmp_path, DATASETS["war_main"], [{"SN_WAR": "WAR1", "API_WELL_NUMBER": API}])
    write_parquet(tmp_path, DATASETS["open_hole_runs"], [
        {
            "SN_OPEN_HOLE": key, "SN_WAR_FK": "WAR1", "BUS_ASC_NAME": "Operator",
            "OPERATIONS_COMPLETED_DATE": "2020-01-01", "TOOL_LOGGING_METHOD_NAME": "LWD",
            "LOG_INTV_TOP_MD": top, "LOG_INTV_BOTM_MD": base,
        }
        for key, top, base in [
            ("reversed", 160, 40), ("overlap", 45, 100), ("coincident", 45, 100),
            ("boundary-only", 40, 50), ("point", 50, 50),
            ("incomplete", 50, None), ("negative", -10, 80),
        ]
    ])
    write_parquet(tmp_path, DATASETS["open_hole_tools"], [
        {"SN_OPEN_HOLE_FK": "overlap", "LOG_TOOL_TYPE_CODE": "GR"},
    ])

    envelope, status = _query(tmp_path, "--md", "50")
    assert status == 0
    assert envelope["query"]["measured_depth_ft"] == 50
    data = envelope["data"]
    inspection = data["inspection"]
    assert inspection["status"] == "ok"
    assert inspection["station"] == data["rows"][0]
    matches = inspection["matches"]
    assert [match["source_record"]["open_hole_id"] for match in matches] == [
        "reversed", "coincident", "overlap", "point",
    ]
    assert [(match["covered_top_md_ft"], match["covered_base_md_ft"], match["clipped"]) for match in matches] == [
        (50, 150, True), (50, 100, True), (50, 100, True), (50, 50, False),
    ]
    assert matches[0]["reported_top_md_ft"] == 40
    assert matches[0]["reported_base_md_ft"] == 160
    assert matches[0]["source_record"]["interval_top_md_ft"] == 160
    assert matches[2]["source_record"]["tool_codes"] == ["GR"]
    assert any(row["group"] == "open_hole_runs" for row in data["evidence_ties"])


def test_linked_depth_inspection_outside_survey_does_not_use_endpoint(tmp_path, write_parquet):
    write_parquet(tmp_path, DATASETS["azimuth"], [_station(50), _station(150)])
    envelope, status = _query(tmp_path, "--md", "49")
    data = envelope["data"]
    assert status == 0
    assert data["status"] == "ok"
    assert data["inspection"] == {
        "measured_depth_ft": 49, "status": "outside_survey", "station": None, "matches": [],
    }


@pytest.mark.parametrize("md", ["-1", "nan", "inf"])
def test_linked_depth_inspection_rejects_invalid_depths(tmp_path, md):
    with pytest.raises(ValueError, match="finite, nonnegative MD"):
        _query(tmp_path, "--md", md)


def test_pick_between_calculated_stations_wraps_azimuth_at_north():
    rows = [
        dict(measured_depth_ft=100, tvd_ft=90, easting_offset_ft=10,
             northing_offset_ft=15, inclination_deg=10, azimuth_deg=359),
        dict(measured_depth_ft=120, tvd_ft=106, easting_offset_ft=12,
             northing_offset_ft=21, inclination_deg=20, azimuth_deg=1),
    ]
    assert _position_at_depth(rows, 110) == {
        "measured_depth_ft": 110, "tvd_ft": 98, "easting_offset_ft": 11,
        "northing_offset_ft": 18, "inclination_deg": 15, "azimuth_deg": 0,
    }
