from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from well_research_dashboard import dashboard
from well_research_production import build_completion_reconciliation, build_production_summary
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


@pytest.fixture
def incomplete_production(tmp_path: Path) -> Path:
    pd.DataFrame([{
        "API_WELL_NUMBER": API, "WELL_NAME": "Test",
        "WELL_NAME_SUFFIX": "", "COMPANY_NAME": "Operator",
    }]).to_parquet(tmp_path / "df_boreholes.parquet", index=False)
    pd.DataFrame({
        "Api Well Number": API,
        "Production Date": pd.to_datetime(["2025-01-01"] * 3 + ["2025-02-01", None]),
        "Completion Name": ["A", "A", "B", "A", "A"],
        "Production Interval Code": "1",
        "Product Code": "O",
        "Monthly Oil Volume": [10, 1, None, 8, 999],
        "Monthly Gas Volume": [1, None, 3, None, 999],
        "Monthly Water Volume": 0,
        "Days On Prod": 10,
        "Well Status Code": "1",
        "Operator Name": "Operator",
        "First Production Date": pd.Timestamp("2025-01-01"),
    }).to_parquet(tmp_path / "df_gom_production.parquet", index=False)
    return tmp_path


def test_missing_volumes_only_count_complete_months_per_product(incomplete_production: Path) -> None:
    well = well_production(incomplete_production, API, trim_inactive=True)
    january, february = well["rows"]
    assert (january["oil_bbl"], january["gas_mcf"], january["water_bbl"]) == (None, None, 0)
    assert (january["oil_bpd"], january["gas_mcfpd"], january["water_bpd"]) == (None, None, 0)
    assert february["oil_bpd"] == pytest.approx(8 / 28)
    assert well["summary"] == {"months": 2, "oil_bbl": 8, "gas_mcf": None, "water_bbl": 0}
    assert any("oil_bbl" in warning and "1 of 2" in warning for warning in well["warnings"])
    stream = next(s for s in well["streams"] if s["completion_name"] == "A")
    assert stream["rows"][0]["oil_bpd"] == pytest.approx(11 / 10)
    assert stream["rows"][0]["gas_mcf"] is None
    assert stream["rows"][0]["gas_mcfpd"] is None

    for group in ("well", "product", "interval", "completion"):
        comparison = production_comparison(
            incomplete_production, [API, "999999999999"], group, date_to="2025-01-01", trim_inactive=True,
        )
        totals = comparison["totals"]
        assert (totals["oil_bbl"], totals["gas_mcf"], totals["water_bbl"]) == (None, None, 0)
        assert comparison["full_range_totals"]["oil_bbl"] == 8
        assert comparison["full_range_totals"]["gas_mcf"] is None
        assert any("1 of 1 in the selected period" in warning for warning in comparison["warnings"])
        first = comparison["series"][0]["rows"][0]
        assert first["gas_mcfpd"] is None
        if group == "completion":
            assert first["oil_bpd"] == pytest.approx(11 / 31)
        else:
            assert first["oil_bpd"] is None


def test_dossier_uses_complete_months_for_totals_and_peaks(incomplete_production: Path) -> None:
    path = incomplete_production / "df_gom_production.parquet"
    production = pd.read_parquet(path)
    production["Monthly Gas Volume"] = production["Monthly Gas Volume"].astype("string").fillna("unknown")
    production.to_parquet(path, index=False)
    summary = build_production_summary(incomplete_production, API)
    assert summary["totals"]["Monthly Oil Volume"] == 8
    assert summary["totals"]["Monthly Water Volume"] == 0
    assert summary["totals"]["Monthly Gas Volume"] is None
    assert summary["peak_months"]["Monthly Oil Volume"] == {
        "date": pd.Timestamp("2025-02-01"), "value": 8,
    }
    assert summary["peak_months"]["Monthly Gas Volume"] == {"date": None, "value": None}

    section = build_completion_reconciliation(incomplete_production, API, 10)
    a, b = section["production"]["combinations"]
    assert a["source_row_count"] == 4
    assert (a["oil_volume"], a["gas_volume"], a["water_volume"]) == (19, None, 0)
    assert (b["oil_volume"], b["gas_volume"], b["water_volume"]) == (None, 3, 0)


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


def test_display_totals_use_selected_series_and_metric_values(incomplete_production):
    from well_research_production_queries import add_metric_volumes

    result = production_comparison(incomplete_production, [API], "completion", 1,
                                   series_keys=[f"{API}:completion:A"])
    assert result["totals"]["oil_bbl"] == 8
    assert result["display"]["totals"]["oil_bbl"] == 19
    assert result["display"]["selected_series"] == 1
    assert result["display"]["nonempty_series"] == 1
    assert sum(item["selected"] for item in result["series"]) == 1
    add_metric_volumes(result)
    assert result["display"]["totals"]["oil_m3"] == pytest.approx(19 * 0.158987294928)
    assert result["display"]["totals"]["gas_m3"] is None
    assert result["series"][0]["rows"][0]["oil_m3_per_day"] == pytest.approx(11 * 0.158987294928 / 31)
    with pytest.raises(ValueError, match="Unknown comparison series"):
        production_comparison(incomplete_production, [API], "completion", series_keys=["bad-key"])


def test_display_trim_preserves_unknown_source_endpoints(incomplete_production):
    result = production_comparison(incomplete_production, [API], "well", trim_inactive=True)
    assert result["series"][0]["row_count"] == 2
    assert result["series"][0]["display_summary"]["months"] == 1
    empty = production_comparison(incomplete_production, [API], "well", date_to="2025-01-01", trim_inactive=True)
    assert empty["display"]["empty_series"] == 1
    assert empty["display"]["nonempty_series"] == 0
    assert empty["totals"]["oil_bbl"] is None


def test_batch_production_keeps_metric_settings_and_selection(incomplete_production):
    import json
    from cx_og_research import build_parser, run

    selection = incomplete_production / "selected.json"
    selection.write_text(json.dumps([API, API]))
    args = build_parser().parse_args([
        "--data-dir", str(incomplete_production), "--selection", str(selection),
        "well", "batch", "production", "--metric", "--trim-inactive",
    ])
    result, status = run(args)
    assert status == 0 and result["data"]["result_count"] == 1
    well = result["data"]["results"][0]["data"]
    assert well["trim_inactive"]
    assert well["summary"]["oil_m3"] == pytest.approx(8 * 0.158987294928)
