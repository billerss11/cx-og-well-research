import duckdb
import pytest

from well_research_bhp import KPA_PER_PSI, bhp_source_units, comparable_bhp
from well_research_config import DATASETS
from well_research_current import raw_well_records
from well_research_engineering import _metric_rows
from well_research_well_context import well_wellbore


@pytest.mark.parametrize(("value", "remark", "unit"), [
    (11, "Waiver approved. Submit within 14 days.", "h"),
    (96, "Test time noted on BHP is 4 days.", "h"),
    (104, "Shut-In Time= 104 hrs (4.3 days).", "h"),
    (557, "Shut-In Time = 13362 hours.", "unverified"),
    (24, "Shut-in time 24 hrs; corrected shut-in time 30 hrs.", "unverified"),
    (999, "Shut-in time 36 days", "suspect"),
])
def test_shut_in_time_classification_and_screening(value, remark, unit):
    assert bhp_source_units({"SI_TIME": value, "REMARK": remark})["SI_TIME"] == unit
    with duckdb.connect() as connection:
        row = connection.sql("SELECT ? AS SI_TIME, ? AS REMARK", params=[value, remark])
        assert comparable_bhp(connection, row).fetchone()[0] == (value if unit == "h" else None)


def test_well_bhp_preserves_raw_fields_and_pressure_reference(tmp_path, write_parquet):
    api = "608105005901"
    survey = {
        "API_WELL_NUMBER": api, "FIELD_NAME_CODE": "GC001", "LEASE_NUMBER": "G12345",
        "COMPLETION_NAME": "S001", "RESERVOIR_NAME": "R1", "BHTST_DATE": "1996-07-20",
        "SI_TIME": 11, "BHTST_TEMP": 999, "BHTST_SI_PRSS": 500, "BHTST_MD": 11000,
        "BHTST_TVD": 10000, "BHTST_PRESSURE": 4400, "REGION_CODE": "G",
        "REMARK": "Measured 4,400 psia at depth; 500 psig tubing",
    }
    path = tmp_path / DATASETS["bhp"]
    write_parquet(tmp_path, path.name, [survey])
    raw = raw_well_records(tmp_path, api, "bhp_surveys", metric=True)
    assert raw["rows"] == [survey]
    units = raw["bhp_units"][0]
    assert units["BHTST_PRESSURE"] == "psia"
    assert units["BHTST_SI_PRSS"] == "psig"
    assert units["BHTST_TEMP"] == "suspect"
    assert well_wellbore(tmp_path, api)["bhp_surveys"][0]["source_units"] == units
    values = raw["bhp_metric"][0]
    assert values["BHTST_PRESSURE"] == {"value": pytest.approx(30336.9320899392), "unit": "kPa(a)"}
    assert values["BHTST_SI_PRSS"] == {"value": pytest.approx(3447.378646584), "unit": "kPa(g)"}
    assert values["BHTST_MD"] == {"value": pytest.approx(3352.8), "unit": "m"}
    assert "BHTST_TEMP" not in values and "SI_TIME" not in values
    next_page = raw_well_records(tmp_path, api, "bhp_surveys", page=2, page_size=1, metric=True)
    assert next_page["total_count"] == 1 and next_page["bhp_units"] == next_page["bhp_metric"] == []
    with duckdb.connect() as connection:
        screened = comparable_bhp(connection, connection.read_parquet(str(path)))
        assert screened.project("BHTST_PRESSURE, BHTST_SI_PRSS, BHTST_TEMP").fetchone() == (4400, None, None)


def test_engineering_metric_keeps_absolute_relative_and_unverified_values_distinct():
    row = {"pressure_at_depth_source": 4400, "pressure_change_source": -100,
           "shut_in_bottomhole_pressure": 1200, "initial_temperature_f": 68,
           "temperature_gradient_f_100ft": 1.8, "pressure_gradient_psi_ft": 1}
    metric = _metric_rows({"columns": dict.fromkeys(row, "number"), "rows": [row]})
    values = metric["rows"][0]["values"]
    assert values == pytest.approx({
        "pressure_at_depth_kpa_abs": 4400 * KPA_PER_PSI, "pressure_change_kpa": -100 * KPA_PER_PSI,
        "initial_temperature_c": 20, "temperature_gradient_c_100m": 1 / 0.3048,
        "pressure_gradient_kpa_m": KPA_PER_PSI / 0.3048,
    })


def test_bhp_table_rank_is_raw_and_identifies_flagged_readings(tmp_path, write_parquet):
    from well_research_core import build_ranked_dataset, describe_table

    write_parquet(tmp_path, DATASETS["bhp"], [
        {"BHTST_PRESSURE": 4250, "REMARK": "4250 psig"},
        {"BHTST_PRESSURE": 99999, "REMARK": None},
    ])
    table = describe_table(tmp_path, "bhp", 2)
    assert table["sample_units"][0]["BHTST_PRESSURE"] == "psig"
    ranked = build_ranked_dataset(tmp_path, "bhp", "BHTST_PRESSURE", 1)
    assert ranked["sample"][0]["BHTST_PRESSURE"] == 99999
    assert ranked["sample_units"][0]["BHTST_PRESSURE"] == "suspect"
    assert ranked["rank_unit"] != "psia" and ranked["warnings"]


def test_gulf_bhp_converts_selected_metric_before_aggregation():
    from well_research_analysis import GulfAnalysis, analyze_wells
    from well_research_indicators import UNITS

    api = "001234567890"
    rows = [dict(api=api, water_depth_ft=10, slope_deg=None)]
    metrics = dict(rows=[dict(api_well_number=api, pressure_psi=4500, temperature_f=68, pressure_test_md_ft=1000)],
                   sources={}, units=UNITS)
    selected, summary = analyze_wells(rows, GulfAnalysis(metric="pressure_psi"), metrics, bhp_metric=True)
    assert summary["metric"] == "pressure_kpa_abs" and summary["unit"] == "kPa(a)"
    assert summary["mean"] == selected[0]["metric_value"] == pytest.approx(4500 * KPA_PER_PSI)
    engineering = selected[0]["engineering"]
    assert engineering["temperature_c"] == pytest.approx(20)
    assert engineering["pressure_test_md_m"] == pytest.approx(304.8)
    assert engineering["pressure_test_tvd_m"] is None
