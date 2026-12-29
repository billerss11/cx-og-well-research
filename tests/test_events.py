"""Small offline WAR release with one reviewed exception and two pressure bases."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from cx_og_research import build_parser, run
from well_research_core import ResearchDataError
from well_research_event_data import ENGINE_VERSION
from well_research_event_query import ROW_COLUMNS

API = "001234567890"
SOURCE = "1" * 64


def receipt(path):
    raw = path.read_bytes()
    return {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


@pytest.fixture
def events(tmp_path, write_parquet):
    tmp_path = tmp_path / "events"
    source = tmp_path / "sources" / SOURCE
    source.mkdir(parents=True)
    write_parquet(source, "reports.parquet", [dict(api=API, report_id="-1", report_digest="report",
                  report_start="2001-02-01", report_end="2001-02-07", operator="Company", rig="Rig A", text="test")])
    report = receipt(source / "reports.parquet")
    (source / "manifest.json").write_text(json.dumps({
        "source_id": SOURCE, "schema_version": 1, "completed_at": "2001-03-01T00:00:00Z",
        "reports": dict(report, bytes=report["size"]), "coverage": {"reports": 1},
    }))
    base = dict.fromkeys(ROW_COLUMNS, "")
    for key in ("report_start", "report_end", "operator", "rig", "decision"):
        del base[key]
    base.update(api=API, report_id="-1", report_digest="report", fields_json='{"shape":{"value":"oval"}}', rules_json="[]",
                f_pressure__unit="psi", f_pressure__qualifier="equal", f_pressure__high=None)
    rows = [
        dict(base, occurrence_id=str(i) * 64, review_key=str(i), f_pressure=value,
             f_pressure__reference=reference, flags_json=json.dumps(flags))
        for i, (value, reference, flags) in enumerate([
            (1000, "gauge", ["conflict"]), (2000, "absolute", []), (3000, "gauge", ["possible_duplicate"]),
            (4000, "gauge", []),
        ])
    ]
    staging = tmp_path / "builds" / "stage"
    staging.mkdir(parents=True)
    write_parquet(staging, "observations.parquet", rows)
    write_parquet(staging, "diagnostics.parquet", [{"reason": "excluded"}])
    meta = json.dumps({
        "topic_key": "test", "matching_digest": "definition", "source_id": SOURCE,
        "engine_version": ENGINE_VERSION, "files": {p.name: receipt(p) for p in staging.glob("*.parquet")},
    }).encode()
    build = hashlib.sha256(meta).hexdigest()
    (staging / "manifest.json").write_bytes(meta)
    staging.rename(staging.parent / build)
    package = {"topic": {"fields": [dict(key="pressure", kind="quantity", family="pressure", unit="psi")]}}
    with closing(sqlite3.connect(tmp_path / "library.sqlite3")) as db, db:
        db.executescript("""
            PRAGMA user_version=1;
            CREATE TABLE settings(singleton, release_id);
            INSERT INTO settings VALUES(1, 'release');
            CREATE TABLE releases(id, source_id, created_at);
            CREATE TABLE topic_versions(topic_key, version, package);
            CREATE TABLE release_topics(release_id, topic_key, version, build_id, matching_digest);
            CREATE TABLE reviews(revision, review_key, decision, reason, created_at, occurrence_id);
            INSERT INTO reviews VALUES(1, '0', 'rejected', 'old', '2001-01-01', 'old');
            INSERT INTO reviews VALUES(2, '0', 'accepted', 'checked', '2001-01-02', 'same key');
        """)
        db.execute("INSERT INTO releases VALUES('release', ?, '2001-03-01')", (SOURCE,))
        db.execute("INSERT INTO topic_versions VALUES('test', 1, ?)", (json.dumps(package),))
        db.execute("INSERT INTO release_topics VALUES('release', 'test', 1, ?, 'definition')", (build,))
    parser = build_parser()

    def invoke(*args):
        return run(parser.parse_args(["--data-dir", str(tmp_path), "events", *args, "--events-dir", str(tmp_path)]))[0]

    return invoke


def test_event_thresholds_keep_unknowns_and_decisions_separate(events):
    args = ["test", "--reference", "pressure=gauge", "--filter", "pressure:gte:2500", "--api", API]
    result = events("query", *args)
    assert result["data"]["rows"][0]["values"]["shape"]["value"] == "oval"
    assert result["warnings"] and result["data"]["war_freshness"] == "unavailable"
    assert result["data"]["counts"] == dict(observations=1, reports=1, wells=1, needs_review=1,
                                           rejected=0, meets=1, fails=1, indeterminate=1)
    stats = events("statistics", *args, "--field", "pressure", "--threshold", "indeterminate")["data"]
    assert stats["qualified"] == 1 and stats["included"] == 0 and stats["selected_apis"] == [API]
    obs = events("detail", "0" * 64, "--review-revision", "2")["data"]
    assert obs["decision"] == "accepted" and obs["source_state"] == "missing"
    assert [r["decision"] for r in obs["reviews"]] == ["accepted", "rejected"]


def test_event_invalid_filters_missing_or_changed_artifacts(events, tmp_path):
    with pytest.raises(ValueError, match="Conflicting"):
        events("query", "test", "--filter", "pressure:gte:2", "--filter", "pressure:lte:1")
    with pytest.raises(ResearchDataError, match="revision"):
        events("query", "test", "--review-revision", "1")
    with pytest.raises(ValueError, match="100"):
        events("query", "test", *(item for i in range(101) for item in ("--api", f"{i:012}")))
    path = tmp_path / "existing.csv"
    path.write_text("original")
    with pytest.raises(ValueError, match="new CSV"):
        events("export", "test", "--csv", str(path))
    assert path.read_text() == "original"
    parquet = next((tmp_path / "events" / "builds").glob("*/observations.parquet"))
    parquet.write_bytes(b"bad!" + parquet.read_bytes()[4:])
    with pytest.raises(ResearchDataError, match="verification"):
        events("query", "test")


def test_event_outputs_cannot_replace_the_library(events, tmp_path, monkeypatch):
    from cx_og_research import main

    root = tmp_path / "events"
    db = root / "library.sqlite3"
    before = db.read_bytes()
    for action in (["releases"], ["query", "test", "--review-revision", "0"]):
        monkeypatch.setattr("sys.argv", ["cli", "--data-dir", str(tmp_path), "--output", str(db),
                                        "events", *action, "--events-dir", str(root)])
        assert main() == 2
        assert db.read_bytes() == before
    with pytest.raises(ValueError, match="outside"):
        events("export", "test", "--csv", str(root / "test.csv"))
    assert not (root / "test.csv").exists()
    early = root / "error.json"
    monkeypatch.setattr("sys.argv", ["cli", "--data-dir", str(tmp_path / "missing"), "--output", str(early),
                                    "events", "releases", "--events-dir", str(root)])
    assert main() == 3 and not early.exists()


def test_event_broken_snapshot_is_unavailable(events, tmp_path):
    path = tmp_path / "events" / "sources" / SOURCE / "reports.parquet"
    path.write_bytes(path.read_bytes()[:-4] + b"bad!")
    with pytest.raises(ResearchDataError):
        events("query", "test")
