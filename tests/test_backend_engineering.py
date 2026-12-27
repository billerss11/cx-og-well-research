from __future__ import annotations

from contextlib import closing
from csv import DictReader
from itertools import islice
from json import dumps

import duckdb
import pytest

from conftest import DATA_DIR, require_desktop

require_desktop()

from backend.repositories.engineering import ANALYSES, EngineeringQuery
from core.app_ready import AppReadyStore

from cx_og_research import build_parser, run
from well_research_core import to_jsonable
from well_research_engineering_catalog import ANALYSES as SKILL_ANALYSES


@pytest.fixture(scope="module")
def store():
    return AppReadyStore(DATA_DIR / "app_ready", DATA_DIR, None)


@pytest.fixture(scope="module")
def parser():
    return build_parser()


def desktop_query(store, topic, q="", filters=(), sort=None, descending=True, chemistry_review=False):
    artifact = store.read_engineering(topic)
    assert artifact is not None, f"Missing current desktop publication for {topic}"
    return EngineeringQuery(topic, artifact, q, list(filters), sort, descending, chemistry_review=chemistry_review)


def skill_page(parser, topic, *args):
    result, exit_code = run(parser.parse_args(["--data-dir", str(DATA_DIR), "engineering", topic, *args]))
    assert exit_code == 0, result["warnings"]
    return result["data"]


def curve_points(rows):
    return sorted(dumps(row, sort_keys=True) for row in to_jsonable(rows))


def assert_page_matches(actual, expected, topic):
    for key in ("columns", "rows", "page", "page_size", "total_count", "sort", "choices",
                "matching_apis", "threshold_counts", "phase_summary"):
        assert to_jsonable(actual[key]) == to_jsonable(expected[key]), key
    assert actual["summary"].keys() == expected["summary"].keys()
    for key, value in expected["summary"].items():
        assert actual["summary"][key] == (pytest.approx(value, rel=1e-12) if isinstance(value, float) else value), key
    if topic in {"drilling", "mud", "pressure"}:
        # The desktop sorts curve points by API and date, with ties in either order.
        assert curve_points(actual["series"]) == curve_points(expected["curves"])
        assert actual["annual"] == []
    else:
        assert actual["series"] == []
        assert to_jsonable(actual["annual"]) == to_jsonable(expected["curves"])


def test_catalog_matches_desktop():
    assert set(SKILL_ANALYSES) == set(ANALYSES)


@pytest.mark.parametrize("topic", sorted(ANALYSES))
def test_current_report_page_matches_desktop(store, parser, topic):
    desktop = desktop_query(store, topic)
    actual = skill_page(parser, topic, "--page-size", "5")
    assert actual["publication"]["version"] == desktop.artifact.path.parent.parent.name
    assert actual["definition_version"] == desktop.artifact.output.get("definition_version", 1)
    assert actual["source_releases"] == desktop.source_releases
    assert_page_matches(actual, desktop.page(1, 5), topic)


@pytest.mark.parametrize(("topic", "member_a", "member_b", "screen", "metric_columns"), [
    ("sand_pressure", "api_a", "api_b", "gap_psi:gte:1000", ("gap_kpa", "pressure_a_kpa_abs")),
    ("sand_water", "api_1", "api_2", "reversed:eq:true", ("min_liquid_m3", "oil_1a_m3")),
])
def test_pair_preset_matches_two_desktop_filters(store, parser, topic, member_a, member_b, screen, metric_columns):
    screened = desktop_query(store, topic, filters=[screen]).page(1, 1)
    pair = screened["rows"][0]
    api_a, api_b = pair[member_a], pair[member_b]
    assert api_a < api_b
    filters = [screen, f"{member_a}:eq:{api_a}", f"{member_b}:eq:{api_b}"]
    desktop = desktop_query(store, topic, filters=filters, descending=False)
    expected = desktop.page(2, 2)
    assert expected["total_count"] > 0
    actual = skill_page(parser, topic, "--pair", api_b, api_a, "--preset", "--ascending",
                        "--page", "2", "--page-size", "2", "--metric")
    assert_page_matches(actual, expected, topic)

    offset = (expected["page"] - 1) * expected["page_size"]
    with closing(desktop.csv(metric=True)) as csv:
        reader = DictReader(next(csv).lstrip("\ufeff").splitlines())
        exported = list(islice(reader, offset, offset + len(expected["rows"])))
    for metric_row, csv_row in zip(actual["metric"]["rows"], exported, strict=True):
        for column in metric_columns:
            assert metric_row["values"][column] == pytest.approx(float(csv_row[column]), rel=1e-12)


@pytest.mark.parametrize("review", [False, True])
def test_chemistry_threshold_matches_desktop(store, parser, review):
    topic = "chemistry"
    filters = ["analyte:eq:H2S", "unit:eq:ppm", "value:gte:10", "source_date:gte:2010-01-01"]
    expected = desktop_query(store, topic, filters=filters, chemistry_review=review).page(1, 5)
    assert expected["threshold_counts"]["matches"] > 0
    assert expected["threshold_counts"]["review"] > 0
    mode = ["--chemistry-review"] if review else []
    actual = skill_page(parser, topic, "--analyte", "H2S", "--unit", "ppm", "--filter", filters[2],
                        "--filter", filters[3], "--page-size", "5", *mode)
    assert_page_matches(actual, expected, topic)


def test_operations_recomputes_for_selected_well(store, parser):
    topic = "operations"
    filters = ["suboperation_code:eq:CASING"]
    group = desktop_query(store, topic, filters=filters).page(1, 1)["rows"][0]
    api = group["well_apis"].split(", ")[0]
    expected = desktop_query(store, topic, q=api, filters=filters).page(1, 5)
    assert expected["total_count"] > 0
    actual = skill_page(parser, topic, "--api", api, "--preset", "--page-size", "5")
    assert_page_matches(actual, expected, topic)


def test_pressure_control_phase_and_annual_counts_match(store, parser):
    topic = "pressure_control"
    phase = "drilling"
    filters = [f"phase:eq:{phase}"]
    api = desktop_query(store, topic, filters=filters).page(1, 1)["rows"][0]["api"]
    expected = desktop_query(store, topic, q=api, filters=filters, sort="ram_test_psi").page(1, 5)
    assert expected["phase_summary"] and expected["curves"]
    actual = skill_page(parser, topic, "--api", api, "--phase", phase, "--sort", "ram_test_psi", "--page-size", "5")
    assert_page_matches(actual, expected, topic)
    annual = skill_page(parser, "annual", topic, "--api", api, "--phase", phase)
    assert annual["rows"] == expected["curves"]


@pytest.mark.parametrize(("topic", "condition"), [
    ("drilling", "depth_status = 'usable'"),
    ("mud", "observation_status = 'usable'"),
    ("pressure", "pressure_at_depth_source IS NOT NULL AND field IS NOT NULL AND lease IS NOT NULL "
                 "AND reservoir_name IS NOT NULL AND completion_name IS NOT NULL"),
])
def test_curve_selection_leaves_table_scope_unchanged(store, parser, topic, condition):
    desktop = desktop_query(store, topic)
    with duckdb.connect() as connection:
        api = connection.execute(
            f"SELECT api FROM read_parquet(?) WHERE {condition} AND length(api) = 12 "
            "GROUP BY api HAVING count(*) >= 2 ORDER BY count(*) DESC, api LIMIT 1",
            [str(desktop.artifact.path)],
        ).fetchone()[0]
    expected = desktop.page(1, 5, [api])
    assert expected["curves"]
    actual = skill_page(parser, topic, "--series-api", api, "--page-size", "5")
    assert_page_matches(actual, expected, topic)
    series = skill_page(parser, "series", topic, "--series-api", api)
    assert curve_points(series["rows"]) == curve_points(actual["series"])
    assert series["total_count"] == expected["total_count"]
