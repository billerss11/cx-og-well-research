import json
from hashlib import sha256

import duckdb
import numpy as np
import pandas as pd
import pytest
import segyio

from cx_og_research import build_parser, run
from spatial.seismic_index import TRACE_DTYPE
from well_research_core import ResearchDataError
from well_research_msl import COORDINATE_VERSION


API = "001234567890"


def test_repeated_transect_positions_do_not_hide_closer_ellipsoidal_match():
    from spatial.seismic_section import GEOD, Section
    from spatial.seismic_ties import _locator

    well = (-91.1, 27.4)
    east = GEOD.fwd(*well, 90, 15.02)[:2]
    north = GEOD.fwd(*well, 0, 14.98)[:2]
    section = Section(np.array([0, 0, 0, 0, 1]), np.array([east] * 4 + [north]),
                      np.ones(5, dtype=bool), np.arange(5), 0, 100)
    match = _locator(section)(well)
    assert match["trace_number"] == 2
    assert match["distance_m"] == pytest.approx(14.98)


@pytest.fixture
def index(tmp_path):
    folder = tmp_path / "seismic" / "volumes" / "fixture"
    folder.mkdir(parents=True)
    spec = segyio.spec()
    spec.format = 5
    spec.tracecount = 4
    spec.samples = [12, 16, 20, 24]
    with segyio.create(str(folder / "data.sgy"), spec) as segy:
        segy.bin[segyio.BinField.Interval] = 4000
        for i in range(4):
            segy.trace[i] = np.arange(4, dtype=np.float32) + i * 10
    traces = np.array([
        (101, 10, (-91.1, 27.4), True), (101, 12, (-91.0996, 27.4), True),
        (102, 10, (-91.1, 27.4002), False), (102, 11, (-91.0998, 27.4002), True),
    ], dtype=TRACE_DTYPE)
    np.save(folder / "traces.npy", traces)
    np.save(folder / "grid.npy", np.array([[0, -1, 1], [2, 3, -1]]))
    manifest = {
        "version": 1, "id": "fixture", "survey_id": "synthetic", "kind": "3d", "label": "Synthetic",
        "source_url": "https://example.test/synthetic", "trace_count": 4, "live_trace_count": 3,
        "sample_count": 4, "sample_start": 12, "sample_step": 4, "endian": "big", "trace_spacing_m": 20,
        "vertical": {"domain": "time", "datum": "MSL", "time_reference": "two_way", "unit": "ms"},
        "inlines": [101, 102], "crosslines": [10, 11, 12], "modes": ["inline", "crossline", "trace", "transect"],
        "map_available": True, "map_geometry": {"type": "Point", "coordinates": [-91.1, 27.4]},
        "source_crs": "EPSG:4326", "affine": [[0, 0.0002], [0.0002, 0], [-91.1, 27.4]],
        "files": {path.name: [path.stat().st_size, path.stat().st_mtime_ns] for path in folder.iterdir()},
    }
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


def _query(data_dir, *args, options=()):
    result, status = run(build_parser().parse_args(["--data-dir", str(data_dir), *options, "seismic", *args]))
    assert status == 0
    coverage = result["coverage"][-1]
    assert coverage["family"] == "seismic" and coverage["source"] in result["provenance"]["datasets"]
    if args[0] == "section":
        assert coverage["record_count"] == 4 and coverage["status"] == "available"
    assert "map_geometry" not in json.dumps(result, allow_nan=False)
    return result["data"]


def test_section_sampling_preserves_indexed_gaps_and_exact_samples(tmp_path, index):
    volumes = _query(tmp_path, "volumes", "--survey", "synthetic")
    assert volumes["items"][0]["inline_axis"] == {"count": 2, "first": 101, "last": 102, "step": 1}
    section = _query(tmp_path, "section", "fixture", "inline", "--number", "101", "--max-samples", "2")
    assert [row["trace_number"] for row in section["trace_summaries"]] == [1, None, 2]
    assert section["position_count"] == 3 and section["missing_trace_count"] == 1
    assert section["amplitude_summary"] == {
        "finite_sample_count": 4, "nonfinite_sample_count": 0, "min": 0, "max": 13,
        "mean": 6.5, "rms": pytest.approx(np.sqrt((0 + 9 + 100 + 169) / 4)),
    }
    trace = _query(tmp_path, "section", "fixture", "trace", "--number", "2", "--sample-number", "2")
    assert trace["sampling"]["first_sample_value"] == 16 and trace["amplitude_summary"]["mean"] == 11
    crossline = _query(tmp_path, "section", "fixture", "crossline", "--number", "10")
    assert crossline["non_live_trace_count"] == 1 and crossline["missing_trace_count"] == 0
    transect = _query(tmp_path, "section", "fixture", "transect", "--start", "-91.1", "27.4",
                      "--end", "-91.0996", "27.4", "--max-traces", "3")
    assert [row["trace_number"] for row in transect["trace_summaries"]] == [1, None, 2]
    assert transect["section_distance_m"] == pytest.approx(39.57, abs=0.1)
    with (index / "grid.npy").open("ab") as out:
        out.write(b"stale")
    assert _query(tmp_path, "volumes")["status"] == "unavailable"
    with pytest.raises(ResearchDataError, match="index no longer matches"):
        _query(tmp_path, "section", "fixture", "trace", "--number", "1")


def _well_sources(data_dir):
    files = []

    def write(name, rows, *, coordinates=False):
        file = data_dir / f"{name}.parquet"
        frame = pd.DataFrame(rows)
        if coordinates:
            frame.attrs["coordinate_version"] = COORDINATE_VERSION
        frame.to_parquet(file, index=False)
        files.append(file)

    write("df_boreholes", [dict(API_WELL_NUMBER=API, REGION_CODE="G", SURF_LONGITUDE_WGS84=-91.1,
                                SURF_LATITUDE_WGS84=27.4, RKB_ELEVATION=10, BH_TOTAL_MD=100, WELL_BORE_TVD=70,
                                WELL_TD_SS=60)], coordinates=True)
    positions = [{"API Number": API, "Longitude": lon, "Latitude": 27.4,
                  "Longitude_WGS84": lon, "Latitude_WGS84": 27.4, "MD": md, "TVD": tvd}
                 for lon, md, tvd in [(-91.1, 70, 60), (-91.0996, 100, 70)]]
    write("df_azimuth", positions, coordinates=True)
    write("df_points", pd.DataFrame(positions).rename(columns={"MD": "Survey Point MD", "TVD": "Survey Point TVD"}),
          coordinates=True)
    write("df_velocity_stations", [dict(API_WELL_NUMBER=API, survey_date="2021-01-15", subsea_depth_ft=depth,
                                        one_way_time=time) for depth, time in [(0, 0), (100, 20)]])
    write("df_paleo_reports", [dict(API_WELL_NUMBER=API, report_id="pick-1", rkb_ft=10, water_depth_ft=5,
                                    ecozone_equivalent=None, first_sample_ft=None, high_sample_ft=None,
                                    low_sample_ft=None, source_remarks=None, report_date="2021-01-15",
                                    release_date="2022-01-15", source_file="header", source_row=1)])
    write("df_paleo_picks", [dict(API_WELL_NUMBER=API, report_id="pick-1", event=event, md_ft=85, tvd_ft=tvd,
                                  source_row=i, confidence="DEF", at_in="AT", source_file="picks", ecozone=None)
                            for i, (event, tvd) in enumerate([("Valid marker", 65), ("Contradictory TVD", 74)])])
    (data_dir / "pipeline_manifest.json").write_text(json.dumps({
        "schema_version": 1, "status": "success", "completed_at": "2026-12-27T02:22:10+00:00",
        "outputs": [{"file": path.name, "bytes": path.stat().st_size, "sha256": sha256(path.read_bytes()).hexdigest()}
                    for path in files],
        "geology_sources": {source: {"status": "verified"} for source in ("paleo", "velocity")},
    }), encoding="utf-8")


def test_calibrated_tie_reuses_exact_api_selection_and_rejects_conflicting_tvd(tmp_path, index):
    _well_sources(tmp_path)
    selection = tmp_path / "selection.json"
    selection.write_text(json.dumps([API]), encoding="utf-8")
    request = ("section", "fixture", "inline", "--number", "101", "--sample-number", "1")
    tie, = _query(tmp_path, *request, options=("--selection", str(selection)))["well_ties"]
    assert tie["status"] == "tied" and tie["msl_rkb_ft"] == 10
    assert tie["velocity_survey_date"] == "2021-01-15"
    assert tie["wellhead_nearest_live_trace"]["distance_m"] == 0
    assert [(p["kind"], p["vertical"], p["source_record_ids"]) for p in tie["points"]] == [
        ("trajectory", 20, []), ("trajectory", 24, []), ("paleo", 22, ["pick-1"]),
    ]
    manifest_path = index / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["vertical"]["datum"] = None
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    tie, = _query(tmp_path, *request, "--api", API)["well_ties"]
    assert tie["status"] == "calibration_unavailable" and tie["points"] == []


def test_tie_rejects_wellhead_replacement_before_survey_read(tmp_path, index, monkeypatch):
    from spatial import seismic_ties

    _well_sources(tmp_path)
    read = seismic_ties.wellheads

    def replace_after_read(directory, apis):
        positions = read(directory, apis)
        path = directory / "df_boreholes.parquet"
        frame = pd.read_parquet(path)
        frame["SURF_LONGITUDE_WGS84"] = -91.0996
        replacement = directory / "replacement.parquet"
        frame.to_parquet(replacement, index=False)
        replacement.replace(path)
        return positions

    monkeypatch.setattr(seismic_ties, "wellheads", replace_after_read)
    with pytest.raises(ResearchDataError, match="changed during the query"):
        _query(tmp_path, "section", "fixture", "inline", "--number", "101", "--api", API)


def test_reported_markers_accept_only_unambiguous_war_and_eor(tmp_path, index):
    from spatial.seismic_markers import EOR, WAR

    _well_sources(tmp_path)
    statements = {
        WAR[0]: f"SELECT '{API}' API_WELL_NUMBER, 'war-1' SN_WAR, DATE '2020-01-01' WAR_START_DT, "
                "DATE '2020-01-03' WAR_END_DT, 10 RKB_ELEVATION, 20 WATER_DEPTH, true date_sequence_valid",
        WAR[1]: "SELECT 'war-1' SN_WAR_FK, id SN_WAR_CSNG_INTV, kind CSNG_INTV_TYPE_CD, 9.625 CASING_SIZE "
                "FROM (VALUES (1, 'C'), (2, 'L')) AS t(id, kind)",
        WAR[2]: "SELECT 'war-1' SN_WAR_FK, id SN_WAR_CSNG_INTV_FK, 10 CSNG_SETTING_TOP_MD, md CSNG_SETTING_BOTM_MD "
                "FROM (VALUES ('1', 85), ('2', 85), ('2', 87)) AS t(id, md)",
        EOR[0]: f"SELECT '{API}' API_WELL_NUMBER, 'eor-1' SN_EOR, DATE '2020-02-01' BOREHOLE_STAT_DT",
        EOR[1]: "SELECT 'eor-1' SN_EOR, 100 BH_TOTAL_MD, 70 WELL_BORE_TVD",
        EOR[2]: "SELECT id SN_EOR_FK, comp SN_EOR_WELL_COMP FROM "
                "(VALUES ('eor-1', 'valid'), ('eor-1', 'ambiguous'), ('eor-2', 'ambiguous')) AS t(id, comp)",
        EOR[3]: "SELECT comp SN_EOR_WELL_COMP_FK, 82 PERF_TOP_MD, 94 PERF_BASE_MD, 64 PERF_TOP_TVD, 68 PERF_BOTM_TVD "
                "FROM (VALUES ('valid'), ('ambiguous')) AS t(comp)",
    }
    with duckdb.connect() as con:
        for name, query in statements.items():
            con.sql(query).to_parquet(str(tmp_path / f"{name}.parquet"))
    tie, = _query(tmp_path, "section", "fixture", "inline", "--number", "101", "--api", API)["well_ties"]
    points = [point for point in tie["points"] if point["source"] in {"war", "eor"}]
    assert [(point["kind"], point["measured_depth_ft"], point["source_record_ids"]) for point in points] == [
        ("casing_shoe", 85, ["war-1/1"]),
        ("perforation_top", 82, ["eor-1/valid"]), ("perforation_bottom", 94, ["eor-1/valid"]),
    ]
