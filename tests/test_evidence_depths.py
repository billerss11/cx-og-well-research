from __future__ import annotations

import math

import pandas as pd
import pytest

from cx_og_research import build_parser, run
from well_research_config import DATASETS


API = "177000000001"


def _query(data_dir):
    return run(build_parser().parse_args(["--data-dir", str(data_dir), "well", "evidence-depths", API]))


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
    envelope, status = _query(tmp_path)
    assert status == 0
    assert envelope["data"]["status"] == "unavailable"
    assert envelope["data"]["rows"] == []
    assert envelope["data"]["warnings"]
