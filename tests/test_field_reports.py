from hashlib import sha256
import json

import duckdb
import pytest

from cx_og_research import _envelope
from well_research_core import ResearchDataError
from well_research_field_reports import register_fields, run_fields


def _run(data_dir, *argv):
    from argparse import ArgumentParser

    parser = ArgumentParser()
    register_fields(parser.add_subparsers(dest="action", required=True))
    result, status = run_fields(parser.parse_args(argv), data_dir, _envelope)
    assert status == 0
    return result


def test_reserve_comparisons_require_adjacent_years_and_valid_publication(tmp_path):
    version = "v1-" + "a" * 24
    release = tmp_path / "engineering_bulk" / "field_reserves" / version
    release.mkdir(parents=True)
    path = release / "field_reserves.parquet"
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE reserves AS
            SELECT 'MC778' AS field_code, reserve_year, make_date(reserve_year, 12, 31) AS effective_date,
                   2001 AS discovery_year, reserve_year AS source_row, original AS original_oil_bbl,
                   cumulative AS cumulative_oil_bbl, remaining AS remaining_oil_bbl,
                   original - 1 AS original_gas_mcf, cumulative AS cumulative_gas_mcf,
                   remaining AS remaining_gas_mcf, original AS original_boe,
                   cumulative AS cumulative_boe, remaining AS remaining_boe
            FROM (VALUES (2020, 100, 20, 80), (2023, 150, 50, 100), (2024, 210, 90, 120))
                r(reserve_year, original, cumulative, remaining)
        """)
        con.table("reserves").to_parquet(str(path))
    (release.parent / "current.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    manifest = {
        "version": version, "schema_version": 1, "table": "field_reserves", "rows": 3,
        "parquet_bytes": path.stat().st_size, "parquet_sha256": sha256(path.read_bytes()).hexdigest(),
        "sources": [{"missing_years": [2021, 2022]}],
    }
    (release / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    result = _run(tmp_path, "reserves", " mc778 ")
    current, prior, _ = result["data"]["rows"]
    assert result["data"]["publication_missing_years"] == [2021, 2022]
    assert result["coverage"][0]["record_count"] == 3
    assert current["effective_date"] == "2024-12-31"
    assert current["products"]["oil"] == {
        "original": 210, "cumulative": 90, "remaining": 120,
        "revision": 60, "cumulative_change": 40, "remaining_change": 20, "difference": 0,
    }
    assert prior["previous_year"] is None
    assert prior["products"]["oil"]["revision"] is None
    assert _run(tmp_path, "reserves", "OTHER")["data"]["status"] == "no_records"
    path.write_bytes(b"invalid")
    unavailable = _run(tmp_path, "reserves", "MC778")
    assert unavailable["data"]["status"] == "source_unavailable"
    assert unavailable["warnings"]


def _write_pipeline(directory, outputs, atlas_status):
    path = directory / "pipeline_manifest.json"
    path.write_text(json.dumps({
        "schema_version": 1, "status": "success", "completed_at": "2026-12-02T08:00:00Z",
        "geology_sources": {"atlas_2024": {"status": atlas_status, "edition": "2024"}},
        "outputs": outputs,
    }), encoding="utf-8")
    return sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def sand_release(tmp_path):
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE df_sand_history AS
            SELECT 2024 AS edition, 'VK786' AS field, '2182' AS play_number, 'MMM_F2' AS play_name,
                   sand_id, sand
            FROM (VALUES (1, 'MID_TEX_W'), (2, 'UP_TEX_W')) s(sand_id, sand);
            CREATE TABLE df_sand_completion_history AS
            SELECT w AS source_row, lpad(w::VARCHAR,12,'0') AS api_well_number, 2024 AS edition,
                   'VK786' AS field, '2182' AS play_number, 'MMM-F2' AS play, 'G12119' AS lease,
                   'S01' AS interval_code, DATE '2020-01-01' AS completion_date, 'A' || w AS well_name,
                   'MID_TEX_W' AS sand, 'J2 SAND' AS reservoir_name
            FROM range(1, 7) AS ids(w);
            INSERT INTO df_sand_completion_history
            SELECT * REPLACE(7 AS source_row, 'UP_TEX_W' AS sand)
            FROM df_sand_completion_history WHERE source_row = 5;
            CREATE TABLE df_api_well_completions AS
            SELECT api_well_number, lease AS lease_number, interval_code AS prod_interval_cd,
                   completion_date, null::DATE AS squeezed_date,
                   'completion ' || api_well_number AS source_record_id
            FROM df_sand_completion_history WHERE source_row < 7;
            CREATE TABLE df_gom_production AS
            SELECT lpad(w::VARCHAR, 12, '0') AS "Api Well Number", 'G12119' AS "Lease Number",
                   'S01' AS "Production Interval Code", make_date(2024, m, 1) AS "Production Date",
                   'A' || w AS "Completion Name", 'VK786' AS "Field Name Code", status AS "Well Status Code",
                   product AS "Product Code", injection AS "Injection Volume", oil AS "Monthly Oil Volume",
                   water AS "Monthly Water Volume", 29 AS "Days On Prod", 0 AS "Monthly Gas Volume"
            FROM (VALUES
                (1,1,'4','S',0,0,0),    (2,1,'09','O',0,150,100),
                (1,2,'04','S',60,0,0),  (2,2,'09','O',0,280,210),
                (1,3,'04','S',90,0,0),  (2,3,'09','O',0,300,300),
                (1,4,'04','S',110,0,0), (2,4,'09','O',0,420,NULL),
                (3,2,'05','S',10,0,0), (4,2,'06','G',0,0,155),
                (5,2,'04','S',10,0,0),
                (6,2,'04','S',10,0,0), (6,2,'04','S',10,0,0)
            ) monthly(w,m,status,product,injection,oil,water);
            CREATE TABLE df_boreholes AS
            SELECT DISTINCT api_well_number, 10000 AS bh_total_md, 29.0 AS botm_latitude_wgs84,
                            -89.0 + 0.01 * source_row AS botm_longitude_wgs84
            FROM df_sand_completion_history WHERE source_row < 3;
            CREATE TABLE df_points AS
            SELECT api AS "API Number", md AS "Survey Point MD",
                   29.0 AS "Latitude_WGS84", -89.0 AS "Longitude_WGS84"
            FROM (VALUES ('000000000001', 10000), ('000000000002', 9000)) p(api, md);
        """)
        outputs = []
        for table, in con.execute("SHOW TABLES").fetchall():
            path = tmp_path / f"{table}.parquet"
            con.table(table).to_parquet(str(path))
            outputs.append({"file": path.name, "bytes": path.stat().st_size, "sha256": sha256(path.read_bytes()).hexdigest()})
    return outputs, _write_pipeline(tmp_path, outputs, "local")


def test_sand_series_preserves_matches_exclusions_and_distances(tmp_path, sand_release):
    _, version = sand_release
    sands = _run(tmp_path, "injection", "sands", "vk786")["data"]
    assert sands["version"] == version
    assert sands["sands"][0]["sand_id"] == 1
    assert (sands["first_month"], sands["last_month"]) == ("2024-01", "2024-04")
    result = _run(
        tmp_path, "injection", "series", "VK786", "1", "2024-01", "2024-05", "--version", version,
    )["data"]
    january, february, march, april, may = result["monthly"]
    assert january["water_injection_bbl"] == 0
    assert february["calendar_days"] == 29
    assert february["water_injection_bbl"] == 60
    assert february["calendar_rates_bbl_day"]["water_injection_bbl"] == pytest.approx(60 / 29)
    assert (february["included_count"], february["excluded_count"]) == (2, 5)
    assert march["oil_bbl"] == 300
    assert april["produced_water_bbl"] is None
    assert may["included_count"] == 0 and may["water_injection_bbl"] is None
    excluded = [report for report in result["reports"] if report["assignment"] != "matched"]
    assert [report["assignment"] for report in excluded] == [
        "disposal", "service", "multiple_sands", "multiple_ogor_records", "multiple_ogor_records",
    ]
    assert excluded[1]["reported_water_bbl"] == 155
    assert excluded[1]["produced_water_bbl"] is None
    assert set(excluded[2]["atlas_links"][0]) >= {"source_row", "sand_id"}
    distance, = result["distances"]
    assert distance["injector_position"] == "surveyed_bottomhole"
    assert distance["producer_position"] == "filed_bottomhole"
    assert 1900 < distance["distance_m"] < 2000
    assert result["lagged_changes"] == [
        {"injection_month": "2024-02", "production_month": "2024-03", "injection": 60, "oil": 20, "water": 90},
        {"injection_month": "2024-03", "production_month": "2024-04", "injection": 30, "oil": 120, "water": None},
    ]


def test_injection_filters_and_publication_validation(tmp_path, sand_release):
    outputs, version = sand_release
    query = ("injection", "series", "VK786", "1", "2024-01", "2024-04")
    data = _run(
        tmp_path, *query, "--injector", "000000000001", "--producer", "000000000002",
        "--lag-months", "0", "--basis", "calendar_rate",
    )["data"]
    assert data["monthly"][1]["excluded_count"] == 0
    assert data["lagged_changes"][0]["injection"] == pytest.approx(60 / 29)

    _write_pipeline(tmp_path, outputs, "unavailable")
    with pytest.raises(ValueError, match="publication changed"):
        _run(tmp_path, *query, "--version", version)
    missing = _run(tmp_path, *query)
    assert missing["data"]["monthly"] == []
    assert "unavailable" in missing["warnings"][0]
    assert missing["provenance"]["datasets"] == []
    assert {row["status"] for row in missing["coverage"]} == {"unavailable"}
    _write_pipeline(tmp_path, [row for row in outputs if row["file"] != "df_points.parquet"], "local")
    partial = _run(tmp_path, *query)
    coverage = {row["source"]: row for row in partial["coverage"]}
    assert not coverage["df_boreholes.parquet"]["required"]
    assert coverage["df_points.parquet"]["status"] == "unavailable"
    assert "df_points.parquet" not in partial["provenance"]["datasets"]
    assert partial["data"]["distances"][0]["injector_position"] == "filed_bottomhole"
    _write_pipeline(tmp_path, outputs, "local")
    with pytest.raises(ResearchDataError, match="was not found"):
        _run(tmp_path, "injection", "series", "VK786", "99", "2024-01", "2024-04")
    with pytest.raises(ValueError, match="240 months"):
        _run(tmp_path, "injection", "series", "VK786", "1", "2000-01", "2024-04")
