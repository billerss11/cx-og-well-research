"""Read-only CLI for the published Engineering Events library."""

from __future__ import annotations

import json
from pathlib import Path

from well_research_settings import publication_paths
from well_research_event_data import ENGINE_VERSION, EventRelease, library, source_state
from well_research_event_query import (
    NUMERIC, REVIEW_SCOPES, THRESHOLD_SCOPES, EventQuery, EventReader, diagnostic_query,
)


def register(commands, exact_api):
    actions = commands.add_parser("events", help="Research published WAR observations and evidence.").add_subparsers(
        dest="action", required=True,
    )
    for name in ("list", "describe", "releases", "history", "query", "statistics", "diagnostics", "detail", "export"):
        parser = actions.add_parser(name)
        parser.add_argument("--events-dir", type=Path, help="Folder containing library.sqlite3, builds and sources.")
        if name == "releases":
            continue
        if name == "history":
            parser.add_argument("topic")
            parser.add_argument("--version", type=int, help="Include the definition for one published topic version.")
            continue
        parser.add_argument("--release", help="Use a specific release ID. Defaults to the active release.")
        parser.add_argument("--review-revision", type=int, help="Stop if review decisions have changed.")
        if name == "list":
            parser.add_argument("--query", default="", help="Search topic keys, categories and labels.")
            continue
        if name == "detail":
            parser.add_argument("occurrence_id", help="Return the frozen report, source comparison and review history.")
            continue
        parser.add_argument("topic")
        if name == "describe":
            continue
        if name == "statistics":
            parser.add_argument("--field", default="", help="Summarize this field. Defaults to extraction status.")
        if name == "diagnostics":
            parser.add_argument("--kind", choices=("all", "excluded", "unresolved"), default="all")
        if name == "export":
            parser.add_argument("--csv", type=Path, required=True, help="Write all matching observations to a new CSV.")
        if name in {"query", "diagnostics"}:
            parser.add_argument("--page", type=int, default=1)
        if name in {"query", "export"}:
            parser.add_argument("--sort", default="activity_date")
            parser.add_argument("--ascending", action="store_true")
        if name == "query":
            parser.add_argument("--page-size", type=int, choices=(25, 50, 100), default=25)
        parser.add_argument("--api", type=exact_api, action="append", default=[])
        parser.add_argument("--operator", default="")
        parser.add_argument("--rig", default="")
        parser.add_argument("--date-basis", choices=("activity", "report"), default="activity")
        parser.add_argument("--date-from")
        parser.add_argument("--date-to")
        parser.add_argument("--filter", action="append", default=[], metavar="FIELD:OP[:VALUE]")
        parser.add_argument("--reference", action="append", default=[], metavar="FIELD=REFERENCE")
        parser.add_argument("--threshold", choices=THRESHOLD_SCOPES)
        parser.add_argument("--review", choices=REVIEW_SCOPES, default="default")
        for group in ("value", "date", "duplicate"):
            choices = ["auto", "include", "exclude", "only"]
            if group == "date":
                choices.append("dated")
            parser.add_argument(f"--{group}-flags", choices=choices, default="auto")


def _filter(spec, fields):
    parts = spec.split(":", 2)
    if len(parts) < 2 or parts[0] not in fields:
        raise ValueError(f"Expected FIELD:OP[:VALUE] for an active event field, got {spec!r}")
    key, op = parts[:2]
    result = {"field": key, "op": op}
    if op in {"empty", "filled"} and len(parts) == 2:
        return result
    if op in {"empty", "filled"} or len(parts) != 3:
        raise ValueError("Use FIELD:empty, FIELD:filled or FIELD:OP:VALUE")
    value = parts[2]
    kind = fields[key]["kind"]
    if kind in NUMERIC or kind == "flag":
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ValueError(f"Expected a number or true/false for {key}") from exc
    return dict(result, value=value)


def _query(args, fields):
    refs = {}
    for pair in args.reference:
        key, sep, reference = pair.partition("=")
        if not sep or key in refs:
            raise ValueError("Use one --reference FIELD=REFERENCE per quantity")
        refs[key] = reference
    return EventQuery(
        topic=args.topic, apis=args.api, operator=args.operator, rig=args.rig,
        date_basis=args.date_basis, date_from=args.date_from, date_to=args.date_to,
        filters=[_filter(spec, fields) for spec in args.filter], references=refs, review=args.review,
        value_flags=args.value_flags, date_flags=args.date_flags, duplicate_flags=args.duplicate_flags,
        threshold=args.threshold, sort=getattr(args, "sort", "activity_date"),
        descending=not getattr(args, "ascending", False), page=getattr(args, "page", 1),
        page_size=getattr(args, "page_size", 25),
    )


def _catalog(reader, term):
    pending = reader.unresolved()
    topics = []
    for key, entry in reader.release.topics.items():
        package, meta = entry["package"], entry["metadata"]
        topic, category = package["topic"], package["category"]
        names = [key, *topic["labels"].values(), category["key"], *category["labels"].values()]
        if term.casefold().strip() not in " ".join(names).casefold():
            continue
        topics.append({
            "key": key, "labels": topic["labels"], "category": category, "version": entry["version"],
            "unresolved": pending[key], "fields": [f["key"] for f in topic["fields"] if not f.get("retired")],
            **{name: meta[name] for name in ("observations", "wells", "reports", "diagnostics")},
        })
    topics.sort(key=lambda t: (t["category"].get("order", 0), t["category"]["key"], t["key"]))
    return {"topics": topics, "total_count": len(topics)}


def _history(db, args):
    rows = []
    for row in db.execute("""
        SELECT topic_key, version, action, reason, created_at, package FROM topic_versions
        WHERE topic_key = ? ORDER BY version DESC
    """, (args.topic,)):
        item = dict(row)
        package = json.loads(item.pop("package"))
        if args.version is not None:
            if row["version"] != args.version:
                continue
            item["topic"] = package["topic"]
            item["category"] = package["category"]
        rows.append(item)
    if not rows:
        raise ValueError("Unknown event topic or version")
    return {"rows": rows, "total_count": len(rows)}


def _export(args, reader, query):
    if args.output and args.csv.resolve() == args.output.resolve():
        raise ValueError("Use different filenames for the CSV and the JSON or Markdown result.")
    chunks = reader.export_csv(query)
    args.csv.parent.mkdir(parents=True, exist_ok=True)
    try:
        stream = args.csv.open("x", encoding="utf-8", newline="")
    except FileExistsError as exc:
        raise ValueError("Choose a new CSV filename.") from exc
    try:
        with stream:
            stream.writelines(chunks)
    except Exception:
        args.csv.unlink(missing_ok=True)
        raise
    return {"csv": str(args.csv), "bytes": args.csv.stat().st_size}


def _research(args, reader, fields, warnings):
    query = _query(args, fields)
    if args.action == "statistics":
        data = reader.statistics(query, args.field)
        data["selected_apis"] = data.pop("apis")
        data["field"] = args.field or "status"
    elif args.action == "diagnostics":
        data = diagnostic_query(reader.release, query, args.kind)
        if data["ignored_filters"]:
            warnings.append("Report diagnostics ignore " + ", ".join(data["ignored_filters"]) + ".")
    elif args.action == "export":
        data = _export(args, reader, query)
    else:
        data = reader.query_events(query)
    if args.action in {"query", "diagnostics"}:
        data.update(page=query.page, page_size=query.page_size)
    data["references"] = {
        key: query.references.get(key) or field.get("reference") or "unspecified"
        for key, field in fields.items() if field["kind"] == "quantity"
    }
    return data


def run(args, data_dir, envelope):
    root = args.events_dir or publication_paths(data_dir, ["ENGINEERING_EVENTS_PATH"]).get("ENGINEERING_EVENTS_PATH")
    root = (root or data_dir.parent / "files" / "engineering_events").expanduser().resolve()
    for destination in (args.output, getattr(args, "csv", None)):
        if destination and destination.resolve().is_relative_to(root):
            raise ValueError("Save the result outside the Engineering Events library.")
    warnings, units, coverage = [], {}, {}
    datasets = ["library.sqlite3"]
    with library(root) as db:
        if args.action == "releases":
            rows = [dict(row) for row in db.execute("""
                SELECT *, id = (SELECT release_id FROM settings WHERE singleton = 1) AS active
                FROM releases ORDER BY created_at DESC
            """)]
            data = {"rows": rows, "total_count": len(rows)}
        elif args.action == "history":
            data = _history(db, args)
        else:
            release = EventRelease(db, root, data_dir, args.release, args.review_revision)
            reader = EventReader(release)
            if release.war_freshness != "current":
                warnings.append(f"Current WAR comparison is {release.war_freshness}. Results use the frozen report snapshot.")
            if any(v != ENGINE_VERSION for v in release.engine_versions):
                versions = ", ".join(release.engine_versions)
                warnings.append(f"Published extraction engine version(s) {versions} differ from v{ENGINE_VERSION}.")
            datasets.extend(["reports.parquet", "observations.parquet"])
            if args.action == "list":
                data = _catalog(reader, args.query)
            elif args.action == "detail":
                data = reader.observation(args.occurrence_id)
                data["source_state"] = source_state(data_dir, data)
                if data["source_state"] != "same":
                    warnings.append(f"Live WAR record is {data['source_state']}. Cite the frozen text.")
            else:
                data = {}
            key = data.get("topic_key", getattr(args, "topic", None))
            if key is not None:
                if key not in release.topics:
                    raise ValueError("Unknown topic in this release. Use events list.")
                entry = release.topics[key]
                package, meta = entry["package"], entry["metadata"]
                fields = {f["key"]: f for f in package["topic"]["fields"] if not f.get("retired")}
                units = {name: field["unit"] for name, field in fields.items() if field.get("unit")}
                if args.action == "describe":
                    data = {"category": package["category"], "topic": package["topic"], "build": meta}
                elif args.action != "detail":
                    data = _research(args, reader, fields, warnings)
                if args.action == "diagnostics":
                    datasets.append("diagnostics.parquet")
                data.update(topic_key=key, topic_version=entry["version"], build_id=entry["build_id"])
            coverage = release.source["coverage"]
            data.update(
                release_id=release.id, active_release_id=release.active_id, review_revision=release.revision,
                source_id=release.source_id, created_at=release.created_at, completed_at=release.source["completed_at"],
                freshness=release.freshness, war_freshness=release.war_freshness,
                engine_versions=release.engine_versions, coverage=coverage,
            )
    query = {key: value for key, value in vars(args).items()
             if key not in {"events_dir", "data_dir", "output", "sample_limit", "sample_limit_explicit", "format"}}
    result = envelope(
        f"events.{args.action}", query, data, data_dir=data_dir, datasets=[],
        source_family="Engineering Events / BSEE Well Activity Reports",
        join_identifier="Published topic version, occurrence ID, API, WAR report ID and report digest",
        warnings=warnings, units=units,
    )
    result["provenance"]["datasets"] = datasets
    if coverage:
        result["coverage"].append({"source": "reports.parquet", "record_count": coverage["reports"],
                                   "status": "available", "required": True, "family": "Frozen WAR reports"})
    return result, 0
