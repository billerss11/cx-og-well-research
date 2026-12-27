from __future__ import annotations

from hashlib import sha256
import json

import duckdb
import pytest

from cx_og_research import build_parser, run
from well_research_geology import _selected_totals

API_A = "608084001500"
API_B = "608084004100"
EVENT = "Lower Pliocene (Zanclean) Globorotalia margaritae"
DEEPER = "Lower Miocene (Burdigalian) Cyclicargolithus abisectus"


@pytest.fixture
def publication(tmp_path):
    with duckdb.connect() as db:
        db.execute("""
            CREATE TABLE df_boreholes AS
            FROM (VALUES (?, 'KC102', 'G', 50), (?, 'KC102', 'G', 50))
            t(API_WELL_NUMBER, FIELD, REGION_CODE, RKB_ELEVATION);
        """, [API_A, API_B])
        db.execute("""
            CREATE TABLE df_paleo_reports AS
            SELECT API_WELL_NUMBER, report_id, 50 AS rkb_ft, 400 AS water_depth_ft,
                   NULL::VARCHAR AS ecozone_equivalent, NULL::INTEGER AS first_sample_ft,
                   NULL::INTEGER AS high_sample_ft, NULL::INTEGER AS low_sample_ft,
                   NULL::VARCHAR AS source_remarks, DATE '2009-11-11' AS report_date,
                   DATE '2019-09-14' AS release_date, 'headers' AS source_file,
                   row_number() OVER (ORDER BY API_WELL_NUMBER, report_id) AS source_row
            FROM df_boreholes CROSS JOIN (VALUES ('1'), ('2')) t(report_id);
        """)
        db.execute("""
            CREATE TABLE df_paleo_picks AS
            SELECT *, 'DEF' AS confidence, 'AT' AS at_in, 'picks' AS source_file, NULL::VARCHAR AS ecozone
            FROM (VALUES (?, '1', ?, 700, 700, 1), (?, '2', ?, 720, 720, 2),
                         (?, '1', ?, 750, 750, 3), (?, '1', ?, 1000, 1000, 4),
                         (?, '1', ?, 1070, 1070, 5))
            t(API_WELL_NUMBER, report_id, event, md_ft, tvd_ft, source_row);
        """, [API_A, EVENT, API_A, EVENT, API_B, EVENT, API_A, DEEPER, API_B, DEEPER])
        db.execute("""
            CREATE TABLE df_points AS
            SELECT API_WELL_NUMBER AS "API Number", depth AS "Survey Point MD", depth AS "Survey Point TVD"
            FROM df_boreholes CROSS JOIN (VALUES (500),(1500)) t(depth);
        """)
        outputs = []
        for (name,) in db.execute("SHOW TABLES").fetchall():
            file = tmp_path / f"{name}.parquet"
            db.table(name).to_parquet(str(file))
            outputs.append({"file": file.name, "bytes": file.stat().st_size, "sha256": sha256(file.read_bytes()).hexdigest()})
    manifest = tmp_path / "pipeline_manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "status": "success", "completed_at": "2026-12-27T02:22:10+00:00",
        "outputs": outputs, "geology_sources": {"paleo": {"status": "verified"}},
    }), encoding="utf-8")
    return tmp_path


def query(publication, *tokens):
    args = build_parser().parse_args(["--data-dir", str(publication), *tokens])
    result, status = run(args)
    assert status == 0
    return result["data"]


def test_paleo_manual_pick_and_pair_alignment_use_exact_source_row(publication):
    coverage = query(publication, "fields", "geology", "coverage", API_A, API_B)
    assert coverage["wells"] == [{"api": API_A, "marker_count": 2}, {"api": API_B, "marker_count": 2}]
    original = query(publication, "well", "geology", API_A, "--section", "paleo")
    assert all(row["selection_status"] == "competing depths or datums" for row in original["observations"]
               if row["event"] == EVENT)
    selection = ["--version", coverage["version"], "--pick", API_A, EVENT, "2", "2"]
    well = query(publication, "well", "geology", API_A, "--section", "paleo", *selection)
    assert [row["source_row"] for row in well["observations"] if row["selected"]] == [2, 4]
    pair = query(publication, "fields", "geology", "markers", API_A, API_B, "--anchor", EVENT, *selection)
    assert pair["alignment_offset_ft"] == 30
    assert pair["comparisons"][0]["residual_ft"] == 40
    assert [(row["event"], row["residual_ft"]) for row in pair["alignment"]] == [(EVENT, 0), (DEEPER, 40)]
    with pytest.raises(ValueError, match="does not resolve"):
        query(publication, "well", "geology", API_A, "--section", "paleo", *selection[:-1], "1")
    with pytest.raises(ValueError, match="publication changed"):
        query(publication, "well", "geology", API_A, "--section", "paleo", "--version", "0" * 64)


def test_development_total_keeps_field_denominator_and_missing_observations():
    fields = [{"field_code": "KC102", "oil_bbl": 1000}]
    wells = [
        {"field_code": "KC102", "production": {"reported_months": 1, "oil_bbl": 100, "gas_mcf": 120}},
        {"field_code": "KC102", "production": {"reported_months": 1, "oil_bbl": 200, "gas_mcf": None}},
        {"field_code": "KC102", "production": {"reported_months": 0, "oil_bbl": None, "gas_mcf": None}},
        {"field_code": "KC102", "production": None},
    ]
    assert _selected_totals(["KC102"], wells, fields) == [{
        "field_code": "KC102", "well_count": 4, "reporting_well_count": 2,
        "oil_bbl": 300, "gas_mcf": None, "oil_share_pct": 30,
    }]
