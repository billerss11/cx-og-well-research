from __future__ import annotations

from datetime import date

import pytest

from conftest import DATA_DIR, require_desktop

require_desktop()

from backend.repositories.field_development import field_development
from backend.repositories.geology import GeologyRepository
from backend.repositories.gulf_wells import GulfWellRepository
from backend.repositories.wells import WellRepository
from core.app_ready import AppReadyStore

from cx_og_research import build_parser, run
from well_research_core import to_jsonable
from well_research_trajectory import well_trajectory, well_trajectory_analysis


MARKER_APIS = ("608114037305", "608114041901")
SPACING_APIS = ("608174059704", "608174088202")


def query(*tokens):
    result, status = run(build_parser().parse_args(["--data-dir", str(DATA_DIR), *tokens]))
    assert status == 0, result
    return to_jsonable(result["data"])


@pytest.fixture(scope="module")
def geology():
    return GeologyRepository(DATA_DIR, AppReadyStore(DATA_DIR / "app_ready", DATA_DIR, None))


def test_field_marker_coverage_and_correlation_match_backend(geology):
    coverage = geology.coverage(list(MARKER_APIS))
    assert all(row["marker_count"] > 0 for row in coverage["wells"])
    assert query("fields", "geology", "coverage", *MARKER_APIS) == to_jsonable(coverage)

    markers = geology.markers(list(MARKER_APIS), [], coverage["version"])
    assert markers["comparisons"]
    pairs = query("fields", "geology", "markers", *MARKER_APIS, "--version", coverage["version"])
    assert {key: pairs[key] for key in markers} == to_jsonable(markers)
    for comparison in markers["comparisons"]:
        row = next(item for item in pairs["alignment"] if item["event"] == comparison["event"])
        assert row["offset_ft"] == comparison["unaligned_error_ft"]


def test_well_geology_and_shallow_flows_match_backend(geology):
    api = "608114075900"
    expected = to_jsonable(geology.well(api, [], None))
    assert expected["observations"] and expected["stations"]
    assert expected["logs"]
    log_order = ("run_date", "war_id", "run_id", "source_table", "source_row", "eor_id", "eor_interval_id")
    expected["logs"].sort(key=lambda row: tuple((row[key] is None, row[key]) for key in log_order))
    assert query("well", "geology", api) == expected

    flow_api = "608174102800"
    flows = geology.flows([flow_api])["flows"]
    assert any(row["comparison_status"] == "compared" for row in flows)
    assert query("fields", "geology", "flows", flow_api)["flows"] == to_jsonable(flows)


@pytest.mark.parametrize("months", [1, 12])
def test_field_development_windows_match_backend(months):
    field, api = "AC857", "608054005400"
    through = date(2021, 10, 1)
    backend = field_development(
        WellRepository(DATA_DIR), [field], [api], through, months,
    )
    skill = query(
        "fields", "development-history", field, "--api", api,
        "--through", through.isoformat(), "--months", str(months),
    )
    assert {key: skill[key] for key in backend} == to_jsonable(backend)
    well, = backend["wells"]
    assert well["casing"] and well["production"]["reported_months"] > 0
    selected, = skill["selected_totals"]
    assert selected["oil_share_pct"] == pytest.approx(
        100 * well["production"]["oil_bbl"] / backend["fields"][0]["oil_bbl"]
    )


@pytest.mark.parametrize("api", SPACING_APIS)
def test_trajectory_stations_and_analysis_match_backend(api):
    backend = WellRepository(DATA_DIR)
    raw = well_trajectory(DATA_DIR, api)
    assert raw["rows"] and raw["metrics"]
    assert raw == to_jsonable(backend.trajectory(api))

    analysis = well_trajectory_analysis(DATA_DIR, api, 100)
    expected = backend.trajectory_analysis(api, 100)
    assert analysis["summary"] == pytest.approx(expected["summary"], rel=1e-12, abs=1e-8)
    assert len(analysis["rows"]) == len(expected["rows"])
    for actual, reference in zip(analysis["rows"], expected["rows"], strict=True):
        assert {key: actual[key] for key in reference} == pytest.approx(reference, rel=1e-12, abs=1e-8)


@pytest.mark.parametrize("api", ["608114075900", SPACING_APIS[0]])
def test_evidence_depths_match_backend_trajectory(api):
    backend = WellRepository(DATA_DIR).wellbore_evidence(api)
    trajectory = backend["trajectory"]
    skill = query("well", "evidence-depths", api)
    for key in ("status", "source_station_count", "sampling_interval_ft", "first_md_ft", "last_md_ft",
                "outside_evidence_depth_count"):
        assert skill[key] == trajectory[key]
    assert trajectory["status"] == "ok"
    assert any(tie["status"] == "tied" for tie in skill["evidence_ties"])
    assert len(skill["rows"]) == len(trajectory["rows"])
    origin = trajectory["rows"][0]
    for actual, reference in zip(skill["rows"], trajectory["rows"], strict=True):
        assert actual == pytest.approx({
            "measured_depth_ft": reference["measured_depth_ft"],
            "tvd_ft": reference["tvd_ft"],
            "easting_offset_ft": reference["easting_ft"] - origin["easting_ft"],
            "northing_offset_ft": reference["northing_ft"] - origin["northing_ft"],
            "inclination_deg": reference["inclination_deg"],
            "azimuth_deg": reference["azimuth_deg"],
        }, rel=1e-12, abs=1e-8)


def test_spacing_datum_screen_and_distance_match_desktop():
    backend = GulfWellRepository(DATA_DIR)
    references = backend.spacing_references(list(SPACING_APIS), backend.survey_version)
    skill = query("fields", "spacing", SPACING_APIS[0], "--api", SPACING_APIS[1], "--strict")
    assert len(skill["rows"]) == 1
    for api, reference in references.items():
        screen = skill["surveys"][api]
        for expected_key, actual_key in {
            "msl_status": "status", "msl_display_level": "display_level", "msl_rkb_ft": "rkb_ft",
            "end_md_delta_ft": "end_md_delta_ft", "end_tvd_delta_ft": "end_tvd_delta_ft",
            "points_end_tvd_delta_ft": "points_end_tvd_delta_ft",
        }.items():
            assert screen[actual_key] == reference[expected_key]

    closest, = skill["rows"]
    # MC807 pair and expected values from the desktop FieldWellSpacing test.
    assert closest["reference_md_ft"] == pytest.approx(26743.438, abs=0.005)
    at_md = query("fields", "spacing", SPACING_APIS[0], "--api", SPACING_APIS[1], "--strict", "--md", "26743.4")
    neighbor, = at_md["rows"]
    assert neighbor["neighbor_md_ft"] == pytest.approx(20194.53736, abs=0.0005)
    assert neighbor["distance_m"] == pytest.approx(13.64813, abs=0.00005)
    assert neighbor["horizontal_m"] == pytest.approx(8.88131, abs=0.00005)
