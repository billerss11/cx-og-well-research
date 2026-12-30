"""CLI access to verified, read-only engineering publications."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import duckdb
import pyarrow.parquet as pq
from pyarrow import ArrowException

from well_research_bhp import KPA_PER_PSI, METERS_PER_FOOT
from well_research_current import ResearchDataError
from well_research_engineering_catalog import (
    ANALYSES, ANNUAL_SERIES, ATLAS_EDITIONS, CURRENT_ATLAS_TOPICS, GEOLOGY_SOURCES,
    PRESETS, REPORT_VERSIONS, WELL_LOOKUP, geology_releases,
)
from well_research_engineering_query import (
    MAX_WELL_LIST, SERIES_TOPICS, EngineeringPublicationIncomplete, EngineeringQuery, Report,
)
from well_research_sources import Sources


PAIRED_COLUMNS = {"sand_pressure": ("api_a", "api_b"), "sand_water": ("api_1", "api_2")}
LEGACY_TOPICS = {"sands", "well_tests", "chemistry"}
SOURCE_STATUSES = {"verified", "retained", "local"}
SUPPLEMENTAL_SOURCES = {"gas_disposition": "ogor_b", "platform_output": "platform_production"}
OPERATORS = {
    "text": ["eq", "contains", "empty", "filled"],
    "date": ["eq", "gte", "lte", "empty", "filled"],
    "number": ["eq", "gte", "lte", "empty", "filled"],
    "boolean": ["eq", "empty", "filled"],
}

BBL_TO_M3 = 0.158987294928
MCF_TO_M3 = 28.316846592
FRACTIONS_AS_PCT = {
    "cut_1a", "cut_1b", "cut_2a", "cut_2b", "water_cut", "flared_share", "vented_share", "flare_vent_share",
    "oil_calendar_ratio", "oil_producing_ratio", "gas_calendar_ratio", "gas_producing_ratio",
}

# Numeric fields whose units cannot be read from their suffix.
FIELD_UNITS = {
    **dict.fromkeys(FRACTIONS_AS_PCT, "fraction"),
    "depth": "ft", "oil": "bbl", "gas": "Mcf", "cost": "USD", "mud_weight": "ppg",
    "boe_pd": "BOE/day", "permeability_md": "mD", "water_cut_change": "fraction",
    **dict.fromkeys(("days_to_workover_report", "days_to_workover_eor_status", "days_to_planned_workover",
                     "days_since_inventory", "days_to_next_war_evidence", "days_since_previous_application"), "days"),
}
UNIT_SUFFIXES = {
    "_ft_per_day": "ft/day", "_bbl_per_day": "bbl/day", "_mcf_per_day": "Mcf/day",
    "_bpd": "bbl/day", "_mcfpd": "Mcf/day", "_bbl_per_100ft": "bbl/100 ft",
    "_psi_ft": "psi/ft", "_ft3": "ft³",
    "_psia": "psia", "_psi": "psi", "_bbl": "bbl", "_mcf": "Mcf", "_ft": "ft",
    "_in": "in", "_ppg": "ppg", "_usd": "USD", "_deg": "degrees", "_pct": "%",
    "_hr": "h", "_hours": "h", "_days": "days", "_acres": "acres",
}
METRIC_PROPERTIES = {
    **{
        column: (column.removesuffix("_source") + "_kpa_abs", KPA_PER_PSI, "kPa(a)")
        for column in ("pressure_at_depth_source", "prior_pressure_at_depth_source", "shut_in_pressure_source")
    },
    **{
        column: (column.removesuffix("_psia") + "_kpa_abs", KPA_PER_PSI, "kPa(a)")
        for column in ("pressure_a_psia", "pressure_b_psia", "prior_pressure_psia", "pressure_psia")
    },
    **{
        column: (column.removesuffix("_source").removesuffix("_psi") + "_kpa", KPA_PER_PSI, "kPa")
        for column in ("pressure_change_source", "pressure_change_psi", "flowing_tubing_pressure", "shut_in_pressure",
                       "casing_line_pressure", "gap_psi", "initial_pressure_psi",
                       "prior_initial_pressure_psi", "current_initial_pressure_psi")
    },
    "initial_temperature_f": ("initial_temperature_c", 5 / 9, "°C"),
    **{
        column: (column.removesuffix("_psi_ft") + "_kpa_m", KPA_PER_PSI / METERS_PER_FOOT, "kPa/m")
        for column in ("pressure_gradient_psi_ft", "prior_station_gradient_psi_ft", "station_gradient_psi_ft")
    },
    "temperature_gradient_f_100ft": ("temperature_gradient_c_100m", 5 / 9 / METERS_PER_FOOT, "°C/100 m"),
    **{
        column: (column.removesuffix("_bbl_per_100ft") + "_m3_per_100m", BBL_TO_M3 / METERS_PER_FOOT, "m³/100 m")
        for column in ("oil_bbl_per_100ft", "median_oil_bbl_per_100ft")
    },
    "water_cut_change": ("water_cut_change_pct_points", 100, "percentage points"),
}


def _name(topic: str) -> str:
    return f"engineering/{topic}.parquet"


def _public_topic(topic: str) -> str:
    return topic.replace("_", "-")


def _topic(value: str) -> str:
    topic = value.replace("-", "_")
    if topic not in ANALYSES:
        raise argparse.ArgumentTypeError(f"unknown engineering topic: {value}")
    return topic


@lru_cache(maxsize=1)
def _labels():
    return json.loads(Path(__file__).with_name("engineering_labels.json").read_bytes())


def _column_matches(columns, text):
    def matches(name):
        return normalized in re.sub(r"[ _-]+", " ", name.casefold())
    normalized = re.sub(r"[ _-]+", " ", text.strip().casefold())
    labels = _labels()["columns"]
    return {key: labels.get(key, []) for key in columns
            if any(matches(name) for name in [key, *labels.get(key, [])])}


def _discover(data, text):
    matches = []
    for row in data["reports"]:
        topic = row["topic"].replace("-", "_")
        info = _labels()["reports"][topic]
        keywords = [topic, *info["titles"], *info["groups"], *info["aliases"]]
        fields = _column_matches(info["keys"], text)
        term = re.sub(r"[ _-]+", " ", text.strip().casefold())
        if not fields and not any(term in re.sub(r"[ _-]+", " ", k.casefold()) for k in keywords):
            continue
        row.update(title=info["titles"][0], title_zh=info["titles"][1],
                   group=info["groups"][0], group_zh=info["groups"][1], key_columns=info["keys"])
        if text:
            row["matched_columns"] = fields
        matches.append(row)
    return {**data, "reports": matches, "matching_count": len(matches),
            "matching_available": sum(row["status"] == "available" for row in matches)}


def _metric_rows(data):
    """Return only converted values, indexed to the unchanged source rows."""
    conversions = {}
    for column, kind in data["columns"].items():
        if kind != "number":
            continue
        if column in METRIC_PROPERTIES:
            name, factor, unit = METRIC_PROPERTIES[column]
            spec = {"name": name, "factor": factor, "unit": unit}
            if column == "initial_temperature_f":
                spec["offset"] = -32 * factor
            conversions[column] = spec
            continue
        key = column.removesuffix("_per_day")
        if column.endswith("_bpd"):
            key = column.removesuffix("_bpd") + "_bbl"
        elif column.endswith("_mcfpd"):
            key = column.removesuffix("_mcfpd") + "_mcf"
        suffix = "/day" if key != column else ""
        if key.endswith("_bbl"):
            factor, unit = BBL_TO_M3, "m³"
        elif key.endswith("_mcf"):
            factor, unit = MCF_TO_M3, "m³"
        elif key.endswith("_ft3"):
            factor, unit = METERS_PER_FOOT ** 3, "m³"
        elif key.endswith("_ft"):
            factor, unit = METERS_PER_FOOT, "m"
        elif key.endswith("_acres"):
            factor, unit = 0.40468564224, "ha"
        elif key in FRACTIONS_AS_PCT:
            factor, unit = 100, "%"
        else:
            continue
        target = {"m³": "m3", "m": "m", "ha": "ha", "%": "pct"}[unit]
        base = key if unit == "%" else key.rsplit("_", 1)[0]
        name = base + "_" + target + ("_per_day" if suffix else "")
        conversions[column] = {"name": name, "factor": factor, "unit": unit + suffix}
    rows = []
    for index, row in enumerate(data["rows"]):
        values = {
            spec["name"]: float(row[column]) * spec["factor"] + spec.get("offset", 0)
            if row.get(column) is not None else None
            for column, spec in conversions.items()
        }
        rows.append({"row_index": index, "values": values})
    return {"source_columns": conversions, "rows": rows}


def _integer(maximum: int):
    def parse(value: str) -> int:
        number = int(value)
        if not 1 <= number <= maximum:
            raise argparse.ArgumentTypeError(f"must be between 1 and {maximum}")
        return number
    return parse


def _api_list(values: list[str], maximum: int = MAX_WELL_LIST, *, legacy: bool = False) -> list[str]:
    apis = []
    for value in values:
        for item in re.split(r"[,，;\s]+", value.strip()):
            number = item.replace("-", "")
            if not re.fullmatch(r"[0-9]{11,12}" if legacy else r"[0-9]{12}", number):
                raise ValueError(f"Invalid API well number: {item!r}")
            apis.append(number)
    unique = list(dict.fromkeys(apis))
    if len(unique) > maximum:
        raise ValueError(f"Select at most {maximum} API well numbers")
    return unique


def _filters(parser: argparse.ArgumentParser, *, single=False) -> None:
    parser.add_argument("-q", "--query", default="", help="Keyword or a list of exact API well numbers.")
    if single:
        parser.add_argument("api", nargs=1, help="Exact API well number.")
    else:
        parser.add_argument("--api", action="append", default=[], help="Exact API well number. Repeat for a list.")
    parser.add_argument("--field", help="Exact field code.")
    parser.add_argument("--lease", help="Exact lease number.")
    parser.add_argument("--interval", dest="interval_code", help="Exact production interval code.")
    parser.add_argument("--analyte", help="Exact analyte, e.g. H2S or CO2.")
    parser.add_argument("--unit", help="Exact measurement unit, e.g. ppm.")
    parser.add_argument("--phase", help="Exact pressure-control phase, e.g. drilling or workover.")
    parser.add_argument("--filter", action="append", default=[], metavar="COLUMN:OP:VALUE")
    parser.add_argument("--preset", action="store_true", help="Apply the desktop report's documented screening filters.")
    parser.add_argument("--pair", nargs=2, metavar=("API_A", "API_B"), help="Select both well members of a paired sand report.")
    parser.add_argument("--sort", metavar="COLUMN")
    parser.add_argument("--ascending", action="store_true", help="Sort in ascending order. Default is descending.")
    parser.add_argument("--chemistry-review", action="store_true", help="Select indeterminate results for a chemistry threshold.")


def _series_filter(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--series-api", action="append", default=[], help="Limit numerical series to these API well numbers, up to six.")


def register_well(well_commands):
    for topic in ("pressure_control", "logging_runs"):
        parser = well_commands.add_parser(_public_topic(topic))
        parser.set_defaults(topic=topic, series_api=[])
        _filters(parser, single=True)
        parser.add_argument("--page", type=_integer(1_000_000), default=1)
        parser.add_argument("--page-size", type=_integer(200), default=25)
        parser.add_argument("--metric", action="store_true", help="Include metric equivalents alongside source rows.")


def register(commands) -> None:
    engineering = commands.add_parser("engineering", help="Query published engineering reports.")
    reports = engineering.add_subparsers(dest="action", required=True)
    listing = reports.add_parser("list", help="Find engineering reports by title, group or key column.")
    listing.add_argument("-q", "--query", default="", help="English or Chinese search term")
    for action in ("options", "suggestions", "annual", "series"):
        parser = reports.add_parser(action, aliases=["describe"] if action == "options" else [])
        parser.add_argument("topic", type=_topic)
        _filters(parser)
        if action == "suggestions":
            parser.add_argument("term")
            parser.add_argument("--wells-only", action="store_true")
        elif action == "series":
            _series_filter(parser)
    for topic in ANALYSES:
        public = _public_topic(topic)
        source = ANALYSES[topic].sources.split(" · ")[0].replace(" {edition}", "")
        parser = reports.add_parser(public, aliases=[topic] if topic != public else [], help=source)
        parser.set_defaults(topic=topic)
        _filters(parser)
        _series_filter(parser)
        parser.add_argument("--page", type=_integer(1_000_000), default=1)
        parser.add_argument("--page-size", type=_integer(200), default=25)
        parser.add_argument("--metric", action="store_true", help="Include metric equivalents alongside source rows.")


def _output(sources: Sources, name: str) -> dict:
    return next((entry for entry in sources.manifest["outputs"]
                 if isinstance(entry, dict) and entry.get("file") == name), {})


def _receipts(manifest: dict) -> dict:
    receipts = manifest.get("geology_sources", {})
    if not isinstance(receipts, dict) or any(not isinstance(row, dict) for row in receipts.values()):
        raise ResearchDataError("Invalid geology source release receipts")
    return receipts


def _source_versions(topic: str, manifest: dict) -> dict[str, str]:
    source = SUPPLEMENTAL_SOURCES.get(topic)
    receipts = manifest.get("engineering_sources", {})
    version = receipts.get(source) if source and isinstance(receipts, dict) else None
    return {source: version} if isinstance(version, str) and version else {}


def _check_geology(topic: str, manifest: dict) -> list[dict]:
    receipts = _receipts(manifest)
    releases = geology_releases(topic, receipts)
    required = GEOLOGY_SOURCES.get(topic, [item["source"] for item in releases])
    if (topic in GEOLOGY_SOURCES or releases) and any(
        receipts.get(key, {}).get("status") not in SOURCE_STATUSES for key in required
    ):
        raise ResearchDataError("Required geology release unavailable: " + ", ".join(required))
    return releases


def _report(sources: Sources, data_dir: Path, topic: str, *, with_lookup: bool = True) -> Report:
    name = _name(topic)
    versions = (1, 2) if topic in {"sands", "well_tests"} else (REPORT_VERSIONS.get(topic, 1),)
    path = sources.artifact(name, versions=versions)
    entry = _output(sources, name)
    _check_geology(topic, sources.manifest)
    if not with_lookup:
        return Report(path, entry, None)
    lookup = data_dir / "df_boreholes.parquet"
    if "definition_version" in entry:
        try:
            lookup = sources.artifact(WELL_LOOKUP)
        except ResearchDataError:
            lookup = None
    return Report(path, entry, lookup if lookup and lookup.is_file() else None)


def _coverage(source: str, count: int | None, *, required: bool = True) -> dict:
    return {
        "source": source, "family": "engineering", "record_count": count,
        "status": "available" if count is not None else "unavailable", "required": required,
    }


def _relative(path: Path, data_dir: Path) -> str:
    return path.relative_to(data_dir.resolve()).as_posix()


def report_status(data_dir: Path) -> dict:
    reports = []
    publication = {"status": "unavailable", "version": None, "pipeline_completed_at": None}
    lookup = {"status": "unavailable", "source": WELL_LOOKUP, "record_count": None}
    sources = Sources(data_dir)
    try:
        publication.update(
            status="available", version=sources.version_dir.name,
            pipeline_completed_at=sources.publication["completed_at"],
        )
        try:
            path = sources.artifact(WELL_LOOKUP)
            lookup.update(
                status="available", source=_relative(path, data_dir),
                record_count=pq.read_metadata(path).num_rows,
            )
        except (ResearchDataError, OSError, ValueError) as error:
            lookup["reason"] = str(error)
    except (ResearchDataError, OSError, ValueError) as error:
        publication["reason"] = str(error)

    for topic, analysis in ANALYSES.items():
        row = {
            "topic": _public_topic(topic), "expected_definition_version": REPORT_VERSIONS.get(topic, 1),
            "definition_version": None, "sort": analysis.sort, "preset": PRESETS[topic],
            "annual": topic in ANNUAL_SERIES, "series": topic in SERIES_TOPICS,
            "grain": analysis.grain, "source_family": analysis.sources.replace("{edition} ", "").replace("{edition}xref", "xref"),
            **_coverage(_name(topic), None, required=False),
        }
        try:
            if publication["status"] != "available":
                raise ResearchDataError(publication["reason"])
            entry = _output(sources, _name(topic))
            row["definition_version"] = entry.get("definition_version", 1) if entry else None
            row["source_releases"] = geology_releases(topic, _receipts(sources.manifest))
            artifact = _report(sources, data_dir, topic, with_lookup=False)
            if versions := _source_versions(topic, sources.manifest):
                row["source_versions"] = versions
            if topic in CURRENT_ATLAS_TOPICS:
                resolved = _analysis(topic, row["source_releases"], available=True)
                row.update(source_family=resolved.sources, grain=resolved.grain)
            schema = pq.read_schema(artifact.path)
            if analysis.sort not in schema.names and not (
                topic == "sands" and "definition_version" not in artifact.output and "api" in schema.names
            ):
                raise ResearchDataError(f"Published report lacks {analysis.sort}")
            row.update(_coverage(_relative(artifact.path, data_dir), pq.read_metadata(artifact.path).num_rows, required=False))
        except (ResearchDataError, OSError, ValueError) as error:
            row["reason"] = str(error)
        reports.append(row)
    return {
        "publication": publication, "well_lookup": lookup, "reports": reports,
        "available_count": sum(row["status"] == "available" for row in reports), "total_count": len(reports),
    }


def _analysis(topic: str, releases: list[dict], *, available: bool):
    analysis = ANALYSES[topic]
    if topic not in CURRENT_ATLAS_TOPICS:
        return analysis
    edition = next(
        (release["source"].removeprefix("atlas_") for release in releases
         if release["source"] in ATLAS_EDITIONS and release["status"] in SOURCE_STATUSES),
        "2023" if available else "",
    )
    grain = analysis.grain
    if edition and edition != "2023":
        grain += " / completion date"
        if topic == "well_tests":
            grain += " / completion name / test date within a unique active period"
    sources = analysis.sources.format(edition=edition).replace("  ", " ")
    return replace(analysis, sources=sources, grain=grain)


def _comparisons(topic: str, rows: list[dict]) -> list[dict]:
    if topic not in {"sand_revisions", "sand_water", "workovers", "incidents", "chemistry"}:
        return []
    comparisons = []
    for index, row in enumerate(rows):
        detail = {"row_index": index}
        if topic == "sand_revisions":
            detail["assessments"] = [
                {"property": key[6:], "prior": value, "current": row["current_" + key[6:]],
                 "changed": value != row["current_" + key[6:]]}
                for key, value in row.items()
                if key.startswith("prior_") and key != "prior_edition" and "current_" + key[6:] in row
            ]
            detail["assessments"].sort(key=lambda entry: not entry["changed"])
        elif topic == "sand_water":
            detail["wells"] = []
            for n in (1, 2):
                a, b = row.get(f"cut_{n}a"), row.get(f"cut_{n}b")
                wetter = None if a is None or b is None else "a" if a > b else "b" if b > a else "equal"
                detail["wells"].append({
                    "api": row.get(f"api_{n}"), "cut_a_pct": None if a is None else 100 * a,
                    "cut_b_pct": None if b is None else 100 * b, "wetter_sand": wetter,
                })
        elif topic in {"workovers", "incidents"}:
            detail["production_windows"] = {}
            for key in ("oil_bbl", "gas_mcf", "water_bbl", "producing_days", "oil_bbl_per_day", "gas_mcf_per_day"):
                if (column := "pre_" + key) not in row:
                    continue
                before, after = row[column], row.get("post_" + key)
                detail["production_windows"][key] = {
                    "before": before, "after": after,
                    "change_pct": 100 * (after - before) / before if before is not None and after is not None and before > 0 else None,
                }
        else:
            source_id, source_type, basis = row.get("source_id"), row.get("source_type"), row.get("source_date_basis")
            if not source_id or source_type not in {"WAR", "APM"} or (source_type == "APM" and not basis):
                continue
            event = ":submitted" if basis == "apm_submitted" else ":status"
            detail["timeline_event_id"] = f"{source_type}:{source_id}" + (event if source_type == "APM" else "")
        comparisons.append(detail)
    return comparisons


def _units(analysis, columns) -> dict:
    units = {}
    for column in columns:
        unit = FIELD_UNITS.get(column) or next(
            (unit for suffix, unit in UNIT_SUFFIXES.items() if column.endswith(suffix)), None
        )
        if unit:
            units[column] = unit
    units.update(analysis.units or {})
    return units


def _query_args(args) -> tuple[list[str], list[str], list[str] | None]:
    filters = list(args.filter)
    for key in ("field", "lease", "interval_code", "analyte", "unit", "phase"):
        if (value := getattr(args, key)) is not None:
            filters.append(f"{key}:eq:{value.strip()}")
    if args.preset:
        filters.extend(PRESETS[args.topic])
    if args.pair:
        if args.topic not in PAIRED_COLUMNS:
            raise ValueError("--pair applies to sand-pressure or sand-water")
        pair = sorted(_api_list(args.pair, 2))
        if len(pair) != 2:
            raise ValueError("--pair requires two different API well numbers")
        filters.extend(f"{key}:eq:{api}" for key, api in zip(PAIRED_COLUMNS[args.topic], pair))
    filters = list(dict.fromkeys(filters))
    if len(filters) > 12:
        raise ValueError("At most 12 engineering filters are supported")
    if args.api and args.query.strip():
        raise ValueError("Use --api or --query for the API selection")
    apis = _api_list(args.api, legacy=args.topic in LEGACY_TOPICS) if args.api else None
    series_apis = _api_list(getattr(args, "series_api", []), 6)
    if (series_apis or args.action == "series") and args.topic not in SERIES_TOPICS:
        raise ValueError("Numerical series are available for drilling, mud and pressure")
    return filters, series_apis, apis


def run(args, data_dir: Path, envelope) -> tuple[dict, int]:
    if args.action == "list":
        data = _discover(report_status(data_dir), args.query)
        coverage = [{key: row[key] for key in ("source", "record_count", "family", "required", "status")}
                    for row in data["reports"]]
        result = envelope(
            "engineering.list", {"query": args.query}, data, data_dir=data_dir, datasets=[],
            source_family="Published CX engineering reports", join_identifier="Report topic and release",
            warnings=[data["publication"]["reason"]] if "reason" in data["publication"] else [],
        )
        result["coverage"].extend(coverage)
        result["provenance"]["datasets"].extend(row["source"] for row in coverage)
        return result, 0

    topic = args.topic
    command = f"{args.group}.{args.action}"
    if args.action in {"options", "describe", "suggestions", "series", "annual"}:
        command += "." + _public_topic(topic)
    filters, series_apis, apis = _query_args(args)
    if args.action == "suggestions" and len(args.term.strip()) > 256:
        raise ValueError("Engineering suggestion term exceeds 256 characters")
    if args.chemistry_review and topic != "chemistry":
        raise ValueError("--chemistry-review applies to chemistry")
    if args.action == "annual" and topic not in ANNUAL_SERIES:
        raise ValueError(f"{_public_topic(topic)} has no annual breakdown")
    requested_page, size = getattr(args, "page", 1), getattr(args, "page_size", 25)
    parameters = {
        "topic": _public_topic(topic), "filters": filters, "query": args.query, "apis": apis or [],
        "sort": args.sort, "ascending": args.ascending, "page": requested_page, "page_size": size,
        "series_apis": series_apis,
    }
    for key in ("field", "lease", "interval_code", "analyte", "unit", "phase"):
        if (value := getattr(args, key)) is not None:
            parameters[key] = value
    if apis and len(apis) == 1:
        parameters["api"] = apis[0]
    if args.action == "suggestions":
        parameters.update(term=args.term, wells_only=args.wells_only)
    if args.chemistry_review:
        parameters["chemistry_review"] = True
    data, releases, warnings, artifact = None, [], [], None
    coverage = [_coverage(_name(topic), None)]
    query = None
    sources = Sources(data_dir)
    try:
        releases = geology_releases(topic, _receipts(sources.manifest))
        warnings.extend(row["warning"] for row in releases if row.get("warning"))
        artifact = _report(sources, data_dir, topic)
        describe = args.action in {"options", "describe"}
        search = "" if describe else args.query
        query = EngineeringQuery(
            topic, artifact, search, filters, args.sort, not args.ascending,
            chemistry_review=args.chemistry_review, apis=apis,
        )
        if describe:
            data = query.options()
            data["column_labels"] = _column_matches(data["columns"], args.query)
            data["key_columns"] = _labels()["reports"][topic]["keys"]
            data.update(
                preset=PRESETS[topic], default_sort=ANALYSES[topic].sort,
                filter_operators=OPERATORS, units=_units(ANALYSES[topic], query.columns),
            )
        elif args.action == "suggestions":
            data = {"rows": query.suggestions(args.term, args.wells_only)}
        else:
            data = query.page(requested_page, size, series_apis)
            if args.action in {"annual", "series"}:
                data["rows"] = data.pop(args.action)
            else:
                if args.metric:
                    parameters["metric"] = True
                    data["metric"] = _metric_rows(data)
                comparisons = _comparisons(topic, data["rows"])
                if comparisons:
                    data["row_details"] = comparisons
            if query.apis:
                matched = set(data["matching_apis"])
                data["not_returned_apis"] = [api for api in query.apis if api not in matched]
            if topic == "pressure_control" and (
                any(
                    (row.get("ram_test_psi") or 0) > 15000 or (row.get("annular_test_psi") or 0) > 10000
                    for row in data["rows"]
                ) or any(
                    (row["max_ram_test_psi"] or 0) > 15000 or (row["max_annular_test_psi"] or 0) > 10000
                    for row in data["phase_summary"] or []
                )
            ):
                warnings.append("Reported pressure exceeds a WAR data-dictionary range (ram 15,000 psi or annular 10,000 psi).")
            if topic in SERIES_TOPICS and data["summary"].get("wells", 0) > 6 and not series_apis:
                warnings.append("Select up to six API well numbers with --series-api for numerical series.")
        coverage[0] = _coverage(_relative(artifact.path, data_dir), pq.read_metadata(artifact.path).num_rows)
        needs_lookup = (
            args.action == "suggestions" or (bool(search.strip()) and not query.apis)
        ) and bool({"api", "well_apis", "field"}.intersection(query.columns))
        if needs_lookup:
            if artifact.lookup_path:
                coverage.append(_coverage(
                    _relative(artifact.lookup_path, data_dir), pq.read_metadata(artifact.lookup_path).num_rows,
                    required=False,
                ))
            else:
                coverage.append(_coverage(WELL_LOOKUP, None, required=False))
                warnings.append("Published well-name lookup unavailable. Suggestions use names in the report.")
        data.update(
            source_releases=releases, definition_version=artifact.output.get("definition_version", 1),
            publication={"version": sources.version_dir.name, "pipeline_completed_at": sources.publication["completed_at"]},
        )
        if versions := _source_versions(topic, sources.manifest):
            data["source_versions"] = versions
    except (ResearchDataError, EngineeringPublicationIncomplete, duckdb.Error, ArrowException, OSError) as error:
        data = None
        warnings.insert(0, str(error))

    analysis = _analysis(topic, releases, available=artifact is not None)
    result = envelope(
        command, parameters, data, data_dir=data_dir, datasets=[],
        source_family=analysis.sources, join_identifier=analysis.grain,
        warnings=warnings, units=_units(analysis, query.columns if query else ()),
    )
    result["coverage"].extend(coverage)
    result["provenance"]["datasets"].extend(row["source"] for row in coverage)
    if releases and data is None:
        result["provenance"]["source_releases"] = releases
    return result, 3 if data is None else 0
