"""Read the published WAR snapshot and review decisions without opening a writer."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from well_research_core import ResearchDataError
from well_research_current import publication_metadata
from well_research_geology_data import sha256_file

ENGINE_VERSION = "5"
WAR_FILES = ("df_WAR_main.parquet", "df_WAR.parquet")


@contextmanager
def library(root: Path):
    path = root / "library.sqlite3"
    if not path.is_file():
        raise ResearchDataError("No published Engineering Events library. Use --events-dir for a separate library.")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ResearchDataError("Unsupported Engineering Events library schema.")
            yield db
    except (OSError, sqlite3.Error, duckdb.Error, pa.ArrowException, KeyError, TypeError, json.JSONDecodeError) as error:
        raise ResearchDataError(f"Engineering Events data unavailable: {error}") from error


def _artifact(root: Path, identifier: str) -> Path:
    if not re.fullmatch("[a-f0-9]{64}", identifier):
        raise ResearchDataError("Invalid Engineering Events artifact ID.")
    directory = (root / identifier).resolve()
    if directory.parent != root.resolve():
        raise ResearchDataError("Engineering Events artifact lies outside the library.")
    return directory


def _source(root: Path, source_id: str) -> tuple[str, dict]:
    directory = _artifact(root / "sources", source_id)
    meta = json.loads((directory / "manifest.json").read_bytes())
    if meta["source_id"] != source_id or meta["schema_version"] not in (1, 2):
        raise ResearchDataError("The WAR snapshot does not match the selected release.")
    coverage = meta["coverage"]
    files = [("reports.parquet", "reports", coverage["reports"])]
    if meta["schema_version"] == 2:
        files.append(("coverage.parquet", "coverage_file", coverage["header_only"] + coverage["blank_remarks"]))
    for filename, key, rows in files:
        path = directory / filename
        if (path.stat().st_size != meta[key]["bytes"] or pq.read_metadata(path).num_rows != rows
                or sha256_file(path) != meta[key]["sha256"]):
            raise ResearchDataError("The WAR snapshot failed verification.")
    return str(directory / "reports.parquet"), meta


def _build(root, key, topic, source_id):
    directory = _artifact(root / "builds", topic["build_id"])
    raw = (directory / "manifest.json").read_bytes()
    meta = json.loads(raw)
    if (hashlib.sha256(raw).hexdigest() != topic["build_id"]
            or meta["source_id"] != source_id or meta["topic_key"] != key
            or meta["matching_digest"] != topic["matching_digest"]):
        raise ResearchDataError(f"Event build does not match the selected release for {key}.")
    for filename in ("observations.parquet", "diagnostics.parquet"):
        path = directory / filename
        receipt = meta["files"][filename]
        if path.stat().st_size != receipt["size"] or sha256_file(path) != receipt["sha256"]:
            raise ResearchDataError(f"Event data failed verification for {key}.")
    return meta


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _war_freshness(data_dir: Path, source_id: str) -> str:
    """Compare contents, since older publications have no per-file checksums."""
    try:
        manifest = data_dir / "pipeline_manifest.json"
        raw = manifest.read_bytes()
        publication = publication_metadata(raw)
        outputs = publication["outputs"]
        if publication["output_count"] != len(outputs) or any(data_dir.glob(".etl-rollback-*")):
            return "unavailable"
        hashes = {}
        for name in WAR_FILES:
            receipt, = (entry for entry in outputs if entry["file"] == name)
            path = data_dir / name
            hashes[name] = sha256_file(path)
            if (path.stat().st_size != receipt["bytes"] or pq.read_metadata(path).num_rows != receipt["rows"]
                    or receipt.get("sha256", hashes[name]) != hashes[name]):
                return "unavailable"
        if manifest.read_bytes() != raw or any(data_dir.glob(".etl-rollback-*")):
            return "unavailable"
        return "current" if source_id == _digest([2, hashes]) else "stale"
    except (OSError, KeyError, TypeError, ValueError):
        return "unavailable"


class EventRelease:
    def __init__(self, db, root, data_dir, release_id, revision):
        self.root, self.db = root, db
        self.active_id = db.execute("SELECT release_id FROM settings WHERE singleton = 1").fetchone()[0]
        self.id = release_id if release_id is not None else self.active_id
        if not self.id:
            raise ResearchDataError("No Engineering Events release has been published.")
        release = db.execute("SELECT * FROM releases WHERE id = ?", (self.id,)).fetchone()
        if release is None:
            raise ValueError("Unknown Engineering Events release.")
        self.revision = db.execute("SELECT coalesce(max(revision), 0) FROM reviews").fetchone()[0]
        if revision is not None and revision != self.revision:
            raise ResearchDataError("Review revision changed. Refresh the query before continuing.")
        self.source_id = release["source_id"]
        self.created_at = release["created_at"]
        self.topics = {}
        for row in db.execute("""
            SELECT r.topic_key, r.build_id, t.version, t.package, r.matching_digest
            FROM release_topics r LEFT JOIN topic_versions t USING (topic_key, version)
            WHERE r.release_id = ? ORDER BY r.topic_key
        """, (self.id,)):
            entry = dict(row)
            key = entry.pop("topic_key")
            entry["package"] = json.loads(entry["package"])
            self.topics[key] = entry
        self.reviews = db.execute("""
            SELECT review_key, decision FROM reviews JOIN (
                SELECT review_key, max(revision) AS revision FROM reviews GROUP BY review_key
            ) USING (review_key, revision)
        """).fetchall()
        # Release the SQLite read lock before verifying files or streaming a large export.
        db.rollback()
        self.source_path, self.source = _source(root, self.source_id)
        self.war_freshness = _war_freshness(data_dir, self.source_id)
        for key, entry in self.topics.items():
            entry["metadata"] = _build(root, key, entry, self.source_id)
        self.engine_versions = sorted({item["metadata"]["engine_version"] for item in self.topics.values()})
        self.freshness = self.war_freshness
        if self.freshness == "current" and any(v != ENGINE_VERSION for v in self.engine_versions):
            self.freshness = "stale"

    def path(self, topic, filename="observations.parquet"):
        return str(self.root / "builds" / topic["build_id"] / filename)

    def review_history(self, key):
        return self.db.execute(
            "SELECT * FROM reviews WHERE review_key = ? AND revision <= ? ORDER BY revision DESC",
            (key, self.revision),
        )


def _calendar_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).date()
        except ValueError:
            pass
    return None


def _report_row(api, serial, text, raw_start, raw_end, operator, rig) -> dict:
    start, end = _calendar_date(raw_start), _calendar_date(raw_end)
    raw_period = [value.isoformat() if isinstance(value, date) else value for value in (raw_start, raw_end)]
    row = dict(
        api=api, report_id=serial, text=text,
        report_start=start.isoformat() if start else None,
        report_end=end.isoformat() if end else None,
        operator=operator, rig=rig,
    )
    row["report_digest"] = _digest([row, raw_period])
    return row


def source_state(data_dir, row):
    """Compare the exact report including the original reporting times and labels."""
    try:
        with duckdb.connect() as db:
            current = db.execute("""
                SELECT t.TEXT_REMARK, h.WAR_START_DT, h.WAR_END_DT, h.BUS_ASC_NAME, h.RIG_NAME
                FROM read_parquet(?) h LEFT JOIN read_parquet(?) t USING (SN_WAR)
                WHERE h.API_WELL_NUMBER = ? AND h.SN_WAR = ?
            """, [*(str(data_dir / name) for name in WAR_FILES), row["api"], row["report_id"]]).fetchall()
    except (OSError, duckdb.Error):
        return "missing"
    if not current:
        return "missing"
    if len(current) == 1 and _report_row(row["api"], row["report_id"], *current[0])["report_digest"] == row["report_digest"]:
        return "same"
    return "changed"
