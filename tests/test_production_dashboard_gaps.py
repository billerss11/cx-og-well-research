from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from well_research_dashboard import dashboard
from well_research_production_queries import (
    production_comparison,
    well_production,
)


API = "608054000500"


def _write_production_sources(directory: Path) -> None:
    pd.DataFrame(
        {
            "API_WELL_NUMBER": [API],
            "WELL_NAME": ["TEST"],
            "WELL_NAME_SUFFIX": ["A"],
            "COMPANY_NAME": ["Operator"],
        }
    ).to_parquet(directory / "df_boreholes.parquet", index=False)

    rows = []
    for index, month in enumerate(
        pd.date_range("2010-01-01", periods=125, freq="MS")
    ):
        oil = 0 if month in (pd.Timestamp("2011-01-01"), pd.Timestamp("2011-04-01")) else 1
        days = 10
        if index == 1:
            days = None
        elif index == 3:
            days = 0
        elif index == 4:
            days = 32
        rows.append(
            {
                "Api Well Number": API,
                "Production Date": month,
                "Completion Name": "C1",
                "Production Interval Code": "I1",
                "Product Code": "OIL",
                "Monthly Oil Volume": oil,
                "Monthly Gas Volume": 0,
                "Monthly Water Volume": 0,
                "Days On Prod": days,
            }
        )
    rows.extend(
        [
            {
                "Api Well Number": API,
                "Production Date": pd.Timestamp("2010-03-01"),
                "Completion Name": "C1",
                "Production Interval Code": "I1",
                "Product Code": "OIL",
                "Monthly Oil Volume": 2,
                "Monthly Gas Volume": 0,
                "Monthly Water Volume": 0,
                "Days On Prod": 12,
            },
            {
                "Api Well Number": API,
                "Production Date": pd.Timestamp("2010-01-01"),
                "Completion Name": "C2",
                "Production Interval Code": "I2",
                "Product Code": "GAS",
                "Monthly Oil Volume": 0,
                "Monthly Gas Volume": 100,
                "Monthly Water Volume": 0,
                "Days On Prod": 20,
            },
        ]
    )
    pd.DataFrame(rows).to_parquet(
        directory / "df_gom_production.parquet",
        index=False,
    )


def test_well_production_returns_joint_streams_and_validates_reported_days(
    tmp_path: Path,
) -> None:
    _write_production_sources(tmp_path)

    result = well_production(tmp_path, API)

    assert result["row_count"] == 125
    assert result["full_range_row_count"] == 125
    assert result["stream_count"] == 2
    oil = next(stream for stream in result["streams"] if stream["product_code"] == "OIL")
    assert {
        row["production_date"]: row["rate_status"]
        for row in oil["rows"][:5]
    } == {
        "2010-01-01": "valid",
        "2010-02-01": "missing_reported_days",
        "2010-03-01": "conflicting_reported_days",
        "2010-04-01": "nonpositive_reported_days",
        "2010-05-01": "reported_days_exceed_month",
    }
    assert oil["rows"][0]["oil_bpd"] == pytest.approx(0.1)
    assert oil["rows"][1]["oil_bpd"] is None
    assert result["rows"][0]["gas_mcfpd"] == pytest.approx(100 / 31)
    assert result["rows"][0]["rate_basis"] == "calendar_days"


def test_production_comparison_is_full_by_default_and_samples_only_explicitly(
    tmp_path: Path,
) -> None:
    _write_production_sources(tmp_path)

    full = production_comparison(tmp_path, [API], "well")
    sampled = production_comparison(tmp_path, [API], "well", 3)
    grouped = production_comparison(tmp_path, [API], "completion")

    assert len(full["series"][0]["rows"]) == 125
    assert full["series"][0]["truncated"] is False
    assert "sample_limit" not in full
    assert len(sampled["series"][0]["rows"]) == 3
    assert sampled["series"][0]["row_count"] == 125
    assert sampled["series"][0]["truncated"] is True
    assert sampled["sample_limit"] == 3
    assert len(grouped["series"]) == 2
    oil_group = next(
        series
        for series in grouped["series"]
        if series["completion_name"] == "C1"
    )
    assert oil_group["rows"][2]["oil_bpd"] == pytest.approx(3 / 31)
    assert oil_group["rows"][2]["rate_basis"] == "calendar_days"


def test_production_date_window_trim_and_totals_match_visible_rows(
    tmp_path: Path,
) -> None:
    _write_production_sources(tmp_path)

    result = production_comparison(
        tmp_path,
        [API],
        "well",
        date_from="2011-01-01",
        date_to="2011-04-01",
        trim_inactive=True,
    )

    series = result["series"][0]
    assert [row["production_date"] for row in series["rows"]] == [
        "2011-02-01",
        "2011-03-01",
    ]
    assert series["summary"] == {
        "oil_bbl": 2.0,
        "gas_mcf": 0.0,
        "water_bbl": 0.0,
        "months": 2,
    }
    assert series["full_range_summary"]["months"] == 125
    assert result["totals"]["oil_bbl"] == 2.0
    assert result["full_range_totals"]["oil_bbl"] > result["totals"]["oil_bbl"]


def _write_dashboard_sources(directory: Path) -> None:
    pd.DataFrame(
        {
            "API_WELL_NUMBER": ["A", "B", "C"],
            "WELL_SPUD_DATE": pd.to_datetime(
                ["2020-01-01", "2026-02-01", "2026-03-01"]
            ),
            "BOREHOLE_STAT_CD": ["Completed", "Active", "Abandoned"],
            "WATER_DEPTH": [100.0, 1_500.0, 5_500.0],
            "COMPANY_NAME": ["Alpha", "Beta", "Beta"],
            "BH_TOTAL_MD": [1_000.0, 31_000.0, 0.0],
            "WELL_BORE_TVD": [900.0, 30_000.0, None],
            "REGION_CODE": ["G", "G", "P"],
        }
    ).to_parquet(directory / "df_boreholes.parquet", index=False)
    pd.DataFrame(
        {
            "API Number": ["A", "B", "C"],
            "calc_trajectory_type": ["vertical", "horizontal", "directional"],
        }
    ).to_parquet(directory / "df_wellpath_metrics.parquet", index=False)

    production_rows = [
        {
            "Production Date": pd.Timestamp(2024, month, 1),
            "Api Well Number": "A",
            "Monthly Oil Volume": 10,
            "Monthly Gas Volume": 20,
            "Monthly Water Volume": 30,
            "Operator Name": "Alpha",
        }
        for month in range(1, 13)
    ]
    production_rows.extend(
        {
            "Production Date": pd.Timestamp(2026, month, 1),
            "Api Well Number": "B",
            "Monthly Oil Volume": 5,
            "Monthly Gas Volume": 6,
            "Monthly Water Volume": 7,
            "Operator Name": "Beta",
        }
        for month in (1, 2)
    )
    pd.DataFrame(production_rows).to_parquet(
        directory / "df_gom_production.parquet",
        index=False,
    )
    pd.DataFrame(
        {
            "segment_number": ["1", "1", "2"],
            "status_code": ["ACT", "ACT", "ABN"],
            "product_code": ["OIL", "OIL", "GAS"],
            "operator_name": ["Alpha", "Alpha", "Beta"],
            "segment_length_ft": ["1,000", "1,000", "2,000"],
            "approved_date": pd.to_datetime(
                ["2020-01-01", "2020-01-01", "2021-01-01"]
            ),
        }
    ).to_parquet(
        directory / "df_pipeline_permit_segments.parquet",
        index=False,
    )
    pd.DataFrame(
        {
            "COMPLEX_ID_NUM": ["10", "11"],
            "STRUCTURE_NUMBER": ["1", "1"],
            "INSTALL_DATE": ["1/1/2000", "1/1/2010"],
            "REMOVAL_DATE": [pd.Timestamp("2020-01-01"), pd.NaT],
        }
    ).to_parquet(directory / "df_gom_structure.parquet", index=False)
    pd.DataFrame(
        {
            "SN_APD": ["D1", "D1"],
            "APD_STATUS_DT": pd.to_datetime(["2024-01-01", "2024-02-01"]),
        }
    ).to_parquet(directory / "df_apd_main.parquet", index=False)
    pd.DataFrame(
        {
            "application_id": ["M1", "M2"],
            "application_status_date": pd.to_datetime(
                ["2024-01-01", "2026-01-01"]
            ),
            "operation_code": ["COMP", "ABANDON"],
        }
    ).to_parquet(directory / "df_apm_applications.parquet", index=False)
    pd.DataFrame(
        {
            "TYPE": ["Wells Decom Cost", "Wells (Proposed) Decom Cost"],
            "CNT": [2, 1],
            "P50_COST": [100, 50],
            "P70_COST": [120, 60],
            "P90_COST": [150, 80],
            "DTR_COST": [10, 5],
        }
    ).to_parquet(
        directory / "df_mv_decom_cost_totals.parquet",
        index=False,
    )


def test_dashboard_section_scope_and_unique_pipeline_aggregates(
    tmp_path: Path,
) -> None:
    _write_dashboard_sources(tmp_path)

    data, coverage, warnings = dashboard(tmp_path, "pipelines")

    assert set(data) == {"section", "snapshot", "provenance", "pipelines"}
    assert data["section"] == "pipelines"
    assert data["snapshot"]["pipeline_source_row_count"] == 3
    assert data["snapshot"]["pipeline_unique_segment_count"] == 2
    assert data["pipelines"]["operator_rankings"]["active"][0] == {
        "rank": 1,
        "label": "Alpha",
        "value": 0.305,
    }
    assert data["pipelines"]["status_product"] == [
        {"status": "ABN", "product": "GAS", "length_km": 0.61},
        {"status": "ACT", "product": "OIL", "length_km": 0.305},
    ]
    assert len(coverage) == 8
    assert any("one row per segment_number" in warning for warning in warnings)
