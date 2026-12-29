"""Opt-in comparison of the skill with the desktop's published event reader."""

from __future__ import annotations

import pytest

from conftest import DATA_DIR, require_desktop

require_desktop()

from backend.repositories.engineering_events import EngineeringEventsRepository, EventQuery
from backend.repositories.event_diagnostics import diagnostic_query
from core.engineering_events.definitions import ENGINE_VERSION
from core.engineering_events.sources import matches_live_report
from cx_og_research import build_parser, run
from well_research_core import to_jsonable
from well_research_event_data import ENGINE_VERSION as SKILL_ENGINE
from well_research_queries import well_war_record


ROOT = DATA_DIR.parent / "files" / "engineering_events"
pytestmark = pytest.mark.skipif(not (ROOT / "library.sqlite3").is_file(), reason="No event library")


@pytest.fixture(scope="module")
def published():
    repo = EngineeringEventsRepository(ROOT)
    active = repo.library.active()
    if not active or "pipe_recovery" not in active["topics"]:
        pytest.skip("No published starter release")
    return repo, {"release_id": active["id"], "review_revision": repo.library.review_revision()}


def skill(*args):
    parser = build_parser()
    result, status = run(parser.parse_args(["--data-dir", str(DATA_DIR), "events", *args]))
    assert status == 0
    return result["data"]


def test_catalog_and_review_counts(published):
    repo, snapshot = published
    actual = skill("list")
    assert SKILL_ENGINE == ENGINE_VERSION
    assert actual["release_id"] == snapshot["release_id"]
    assert {row["key"]: row["unresolved"] for row in actual["topics"]} == repo.unresolved(**snapshot)
    assert sum(row["observations"] for row in actual["topics"]) >= actual["total_count"]


@pytest.mark.parametrize(("topic", "options", "args"), [
    ("pipe_recovery", dict(review="needs_review", duplicate_flags="only", page=2),
     ["--review", "needs_review", "--duplicate-flags", "only", "--page", "2"]),
    ("cement_top", dict(filters=[dict(field="measured_depth", op="gte", value=10000)],
                        threshold="indeterminate", review="all", sort="measured_depth"),
     ["--filter", "measured_depth:gte:10000", "--threshold", "indeterminate", "--review", "all",
      "--sort", "measured_depth"]),
    ("pressure_test_attempt", dict(date_basis="report", date_from="2021-01-01", date_to="2021-10-31",
                                   filters=[dict(field="test_pressure", op="lte", value=5000)]),
     ["--date-basis", "report", "--date-from", "2021-01-01", "--date-to", "2021-10-31",
      "--filter", "test_pressure:lte:5000"]),
])
def test_event_page(published, topic, options, args):
    repo, snapshot = published
    query = EventQuery(**snapshot, topic=topic, **options)
    expected = to_jsonable(repo.query_events(query))
    actual = skill("query", topic, *args)
    assert expected["rows"]
    assert {key: actual[key] for key in expected} == expected


def test_event_detail_statistics_and_diagnostics(published):
    repo, snapshot = published
    query = EventQuery(**snapshot, topic="pipe_recovery", filters=[dict(field="outcome", op="eq", value="freed")])
    args = [query.topic, "--filter", "outcome:eq:freed"]
    expected = repo.statistics(query, "outcome")
    actual = skill("statistics", *args, "--field", "outcome")
    assert actual["selected_apis"] == expected.pop("apis")
    assert {key: actual[key] for key in expected} == expected
    expected = diagnostic_query(ROOT, query, "excluded")
    actual = skill("diagnostics", *args, "--kind", "excluded")
    assert {key: actual[key] for key in expected} == expected
    occurrence = repo.query_events(query)["rows"][0]["occurrence_id"]
    row = repo.observation(occurrence, **snapshot)
    actual = skill("detail", occurrence, "--release", snapshot["release_id"],
                   "--review-revision", str(snapshot["review_revision"]))
    assert {key: actual[key] for key in row} == row
    assert actual["reviews"] == repo.reviews(occurrence, **snapshot)
    live = well_war_record(DATA_DIR, row["api"], row["report_id"])
    assert (actual["source_state"] == "same") == matches_live_report(row, live)


def test_event_numeric_summary_and_csv(published, tmp_path):
    repo, snapshot = published
    query = EventQuery(**snapshot, topic="pressure_test_attempt", references={"test_pressure": "gauge"},
                       filters=[dict(field="test_pressure", op="gte", value=1000)])
    args = [query.topic, "--reference", "test_pressure=gauge", "--filter", "test_pressure:gte:1000"]
    expected = repo.statistics(query, "test_pressure")
    actual = skill("statistics", *args, "--field", "test_pressure")
    assert actual["selected_apis"] == expected.pop("apis")
    assert actual["mean"] == pytest.approx(expected.pop("mean"))
    assert {key: actual[key] for key in expected} == expected
    path = tmp_path / "events.csv"
    skill("export", *args, "--csv", str(path))
    assert path.read_bytes() == "".join(repo.export_csv(query)).encode()
