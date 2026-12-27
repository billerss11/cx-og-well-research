"""CLI for well geology, field geology, and field development history."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date
from math import inf
import re

import duckdb

from well_research_current import ResearchDataError, _resolve_fields
from well_research_geology_data import FLOW_FILE, Geology
from well_research_geology_history import field_development
from well_research_sources import Sources


PALEO = ["paleo_reports", "paleo_picks"]
CASING = [
    "apd_main", "apd_geologic", "apd_casing_intervals", "apd_casing_sections",
    "eor_main", "eor_geomarkers", "war_main", "war_tubular", "war_tubular_prop",
]
FLUIDS = ["ihl_intervals", "eor_hydrocarbon_intervals", "eor_main", "eor_hydrocarbon_types",
          "open_hole_runs", "war_main"]
HISTORY = ["boreholes", "azimuth", "war_main", "war_main_prop", "war_tubular", "war_tubular_prop",
           "api_well_completions", "production"]
WELL_SECTIONS = {
    "casing": [*CASING, *PALEO],
    "paleo": PALEO,
    "time": [*PALEO, "velocity_stations"],
    "fluids": FLUIDS,
}
GEOLOGY_UNITS = {
    "md": "ft from rig", "tvd": "ft from rig", "subsea": "ft below sea level",
    "shoe_below_own_mudline_ft": "ft below offset well's mudline",
    "reported_flow_bml_ft": "ft below event well's mudline",
    "surface_distance_km": "km", "diameter_in": "in", "one_way_time": "ms",
    "one_way_ms": "ms", "interval_velocity_ft_s": "ft/s",
}


def _api(value):
    if not re.fullmatch(r"[0-9]{12}", value):
        raise argparse.ArgumentTypeError("use the exact 12-digit API well number")
    return value


def _through(value):
    try:
        if re.fullmatch(r"\d{4}-\d{2}(?:-\d{2})?", value):
            return date.fromisoformat(value + "-01" if len(value) == 7 else value)
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("use YYYY-MM or YYYY-MM-DD")


def _marker_options(parser):
    parser.add_argument("--version", help="Publication version from a previous geology result")
    parser.add_argument(
        "--pick", action="append", nargs=4, metavar=("API", "EVENT", "REPORT_ID", "SOURCE_ROW"),
        default=[], help="Choose one exact Paleo observation for an API and event",
    )


def register(well_commands, field_commands):
    well = well_commands.add_parser("geology", help="Paleo, casing and formation, velocity, and intervals")
    well.add_argument("api", type=_api)
    well.add_argument("--section", choices=["all", *WELL_SECTIONS], default="all")
    _marker_options(well)

    geology = field_commands.add_parser("geology", help="Marker coverage, correlation, and shallow flows")
    sections = geology.add_subparsers(dest="geology_section", required=True)
    for name in ("coverage", "markers", "flows"):
        section = sections.add_parser(name)
        section.add_argument("apis", type=_api, nargs="+")
        if name == "markers":
            _marker_options(section)
            section.add_argument("--anchor", help="Exact shared, eligible Paleo event for alignment")
        if name == "flows":
            section.add_argument("--event", help="Exact source page and row, such as 6-4")
            section.add_argument("--radius-km", type=int, choices=[1, 5], default=5)
            section.add_argument("--independent", action="store_true")
            section.add_argument("--comparable-only", action="store_true")

    history = field_commands.add_parser("development-history", help="Well milestones, casing, and production")
    history.add_argument("fields", nargs="+")
    history.add_argument("--api", action="append", type=_api, default=[])
    history.add_argument("--through", type=_through)
    history.add_argument("--months", type=int, choices=[1, 12], default=12)
    history.add_argument("--spud-year", type=int)
    history.add_argument("--rig", help="Initial rig name, as reported")
    history.add_argument("--suspended", action="store_true", help="Only wells with a DSI casing snapshot")


def _picks(args, apis):
    if args.version and not re.fullmatch(r"[0-9a-f]{64}", args.version):
        raise ValueError("Use the 64-character version from the geology result.")
    if args.pick and not args.version:
        raise ValueError("Manual Paleo observations require --version from the release that supplied the observations.")
    if len(args.pick) > 512:
        raise ValueError("Select at most 512 Paleo observations.")
    picks = []
    seen = set()
    for api, event, report_id, row in args.pick:
        if api not in apis or (api, event) in seen:
            raise ValueError("Choose at most one Paleo observation for each selected API and event.")
        if not (1 <= len(event) <= 100 and re.fullmatch(r"[0-9]{1,2}", report_id)
                and re.fullmatch(r"[0-9]{1,10}", row) and 1 <= int(row) <= 2**31 - 1):
            raise ValueError("Use the event, report ID and positive source row from a Paleo observation.")
        seen.add((api, event))
        picks.append({"api": api, "event": event, "report_id": report_id, "source_row": int(row)})
    return picks


def _alignment(markers, apis, anchor):
    events = defaultdict(dict)
    for marker in markers:
        events[marker["event"]][marker["api"]] = marker
    alignment = []
    for event, markers_by_api in events.items():
        a = markers_by_api.get(apis[0], {})
        b = markers_by_api.get(apis[1], {}) if len(apis) == 2 else {}
        a_depth, b_depth = a.get("subsea_ft"), b.get("subsea_ft")
        eligible_pair = (
            a.get("field_pair_status") == b.get("field_pair_status") == "eligible"
            and a.get("field") == b.get("field")
            and a_depth is not None and b_depth is not None
        )
        alignment.append({
            "event": event, "a_subsea_ft": a_depth, "b_subsea_ft": b_depth,
            "offset_ft": b_depth - a_depth if eligible_pair else None,
        })
    shift = next((row["offset_ft"] for row in alignment if row["event"] == anchor), None)
    if anchor and shift is None:
        candidates = [r["event"] for r in alignment if r["offset_ft"] is not None
                      and anchor.casefold() in r["event"].casefold()]
        detail = f" Eligible events containing that text: {candidates[:5]}" if candidates else ""
        raise ValueError("Use the exact full name of a shared eligible event from alignment." + detail)
    for row in alignment:
        offset = row["offset_ft"]
        row["residual_ft"] = offset - shift if offset is not None and shift is not None else None

    def depth(row):
        for key in ("a_subsea_ft", "b_subsea_ft"):
            if row[key] is not None:
                return row[key]
        return inf

    return sorted(alignment, key=lambda row: (depth(row), row["event"])), shift


def _flows(data, args):
    rows = data["flows"]
    if args.event:
        if not re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*", args.event):
            raise ValueError("Select a shallow-flow event by source page and row (for example, 6-4).")
        rows = [row for row in rows if f'{row["source_page"]}-{row["source_row"]}' == args.event]
    events = {}
    candidates = []
    for row in rows:
        event_key = (row["source_page"], row["source_row"])
        if event_key not in events:
            events[event_key] = {
                **{key: row[key] for key in (
                    "source_page", "source_row", "event_api", "event_field", "severity", "inventory_cutoff",
                    "flow_subsea_ft", "event_water_depth_ft", "reported_flow_bml_ft",
                    "verified_flow_bml_ft", "flow_depth_issue",
                )},
                "event_only_status": row["comparison_status"] if row["offset_api"] is None else None,
                "candidate_rows": 0, "comparable_rows": 0,
            }
        distance = row["surface_distance_km"]
        if not row["offset_api"] or distance is None or distance > args.radius_km:
            continue
        if args.independent and (
            row["offset_relation"] != "other_borehole" or row["shoe_position"] == "at or above kickoff"
        ):
            continue
        compared = row["comparison_status"] == "compared" and row["shoe_below_own_mudline_ft"] is not None
        events[event_key]["candidate_rows"] += 1
        events[event_key]["comparable_rows"] += int(compared)
        if compared or not args.comparable_only:
            candidates.append(row)
    data["events"] = list(events.values())
    data["flows"] = candidates if args.comparable_only or args.independent or args.radius_km != 5 else rows


def _history(args, data_dir, envelope):
    if not any(field.strip() for field in args.fields):
        raise ValueError("Select at least one nonblank field.")
    fields, missing = _resolve_fields(data_dir, args.fields)
    if missing:
        raise ValueError("Unknown or ambiguous field: " + ", ".join(missing))
    sources = Sources(data_dir)
    apis = list(dict.fromkeys(args.api))
    if not apis:
        rows = sources._rows(
            f"""SELECT DISTINCT API_WELL_NUMBER AS api
            FROM read_parquet('{sources._dataset("df_boreholes.parquet")}')
            WHERE trim(FIELD) IN (SELECT unnest(?::VARCHAR[])) AND API_WELL_NUMBER IS NOT NULL
            ORDER BY api LIMIT 801""",
            [fields],
        )
        apis = [row["api"] for row in rows]
    if not 1 <= len(apis) <= 800:
        raise ValueError("Select between 1 and 800 wells, using --api to narrow larger fields.")
    data = field_development(sources, fields, apis, args.through, args.months)
    data["wells"] = [
        row for row in data["wells"]
        if (args.spud_year is None or str(row["spud_date"])[:4] == str(args.spud_year))
        and (args.rig is None or row["initial_rig"] == args.rig)
        and (not args.suspended or row["casing_activity"] == "DSI")
    ]
    data["selected_totals"] = _selected_totals(fields, data["wells"], data["fields"])
    return envelope(
        "fields.development-history", {
            "fields": fields, "apis": apis, "through": args.through, "months": args.months,
            "spud_year": args.spud_year, "rig": args.rig, "suspended": args.suspended,
        }, data, data_dir=data_dir, datasets=HISTORY,
        source_family="BSEE Borehole, WAR, API Well Completions, and OGOR-A",
        join_identifier="FIELD / API_WELL_NUMBER / SN_WAR / SN_WAR_CSNG_INTV",
        units={"md": "ft", "diameter_in": "in", "oil_bbl": "bbl", "gas_mcf": "Mcf"},
        derived_fields={
            "oil_share_pct": "Selected reported oil divided by whole-field reported oil for the same months, times 100",
            "casing": "Single qualifying WAR casing inventory, preferring DSI then earliest report end and WAR ID",
        },
    ), 0


def _selected_totals(fields, wells, totals):
    result = []
    field_by_code = {row["field_code"]: row for row in totals}
    for field in fields:
        rows = [row for row in wells if row["field_code"] == field]
        reported = [row["production"] for row in rows if row["production"] and row["production"]["reported_months"]]
        sums = {}
        for product in ("oil_bbl", "gas_mcf"):
            values = [record[product] for record in reported]
            sums[product] = sum(values) if values and None not in values else None
        oil, field_oil = sums["oil_bbl"], field_by_code.get(field, {}).get("oil_bbl")
        result.append({
            "field_code": field, "well_count": len(rows), "reporting_well_count": len(reported),
            **sums, "oil_share_pct": 100 * oil / field_oil if oil is not None and field_oil and field_oil > 0 else None,
        })
    return result


def run(args, data_dir, envelope):
    try:
        if args.action == "development-history":
            return _history(args, data_dir, envelope)
        return _geology(args, data_dir, envelope)
    except (duckdb.Error, OSError) as error:
        raise ResearchDataError(f"Could not read local {args.action} evidence: {error}") from error


def _geology(args, data_dir, envelope):
    geography = Geology(data_dir)
    query = {}
    derived_fields = {}
    if args.group == "well":
        picks = _picks(args, [args.api])
        sections = tuple(WELL_SECTIONS) if args.section == "all" else (args.section,)
        data = geography.well(args.api, picks, args.version, set(sections))
        query.update(api=args.api, section=args.section, version=args.version, picks=picks)
        datasets = ["boreholes", *(source for section in sections for source in WELL_SECTIONS[section])]
    else:
        apis = list(dict.fromkeys(args.apis))
        section = args.geology_section
        limit = 2 if section == "markers" else 800
        if len(args.apis) > limit:
            raise ValueError(f"Select at most {limit} API well numbers for geology {section}.")
        query.update(apis=apis, section=section)
        if section == "coverage":
            datasets = PALEO
            data = geography.coverage(apis)
        elif section == "markers":
            picks = _picks(args, apis)
            datasets = [*PALEO, "boreholes", "points"]
            data = geography.markers(apis, picks, args.version)
            data["alignment"], data["alignment_offset_ft"] = _alignment(data["markers"], apis, args.anchor)
            data["alignment_api_a"] = apis[0]
            data["alignment_api_b"] = apis[-1] if len(apis) == 2 else None
            query.update(version=args.version, picks=picks, anchor=args.anchor)
            derived_fields.update(
                offset_ft="B minus A at the same eligible event, in feet below sea level",
                residual_ft="Alignment offset minus anchor offset, or successive-marker offset minus preceding offset",
            )
        else:
            datasets = ["shallow_water_flows"]
            data = geography.flows(apis)
            _flows(data, args)
            query.update(event=args.event, radius_km=args.radius_km, independent=args.independent,
                         comparable_only=args.comparable_only)
            derived_fields["shoe_minus_flow_bml_ft"] = "Offset shoe below its mudline minus flow below event mudline"
    artifact = data.pop("artifact", None)
    warnings = [
        source["warning"] or f'Geology source {source["source"]} is unavailable in this publication.'
        for source in data["sources"] if source["warning"] or source["status"] == "unavailable"
    ]
    result = envelope(
        f"{args.group}.geology", query, data, data_dir=data_dir, datasets=datasets,
        source_family="BSEE and BOEM geology", join_identifier="Exact 12-digit API well number",
        warnings=warnings, units=GEOLOGY_UNITS, derived_fields=derived_fields,
    )
    if artifact is not None:
        result["coverage"].append({
            "source": FLOW_FILE, "family": "geology", "record_count": artifact["rows"],
            "status": "available", "required": False,
        })
        result["provenance"]["datasets"].append(FLOW_FILE)
    return result, 0
