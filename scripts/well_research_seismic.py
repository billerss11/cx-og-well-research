"""Standalone numerical queries for locally indexed seismic volumes."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from spatial.seismic_index import ID_PATTERN, local_volumes, read_volume
from well_research_core import ResearchDataError


def _identifier(value):
    if not re.fullmatch(ID_PATTERN, value):
        raise argparse.ArgumentTypeError("Expected a local seismic volume or survey ID.")
    return value


def _api(value):
    if not re.fullmatch(r"[0-9]{12}", value):
        raise argparse.ArgumentTypeError("Expected an exact 12-digit API well number.")
    return value


def register(commands):
    seismic = commands.add_parser("seismic", help="Query existing local SEG-Y publications")
    actions = seismic.add_subparsers(dest="action", required=True)
    volumes = actions.add_parser("volumes", help="List verified local seismic volumes")
    volumes.add_argument("--survey", type=_identifier)
    section = actions.add_parser("section", help="Summarize amplitudes, vertical sampling and selected well ties")
    section.add_argument("volume_id", type=_identifier)
    section.add_argument("mode", choices=("line", "inline", "crossline", "trace", "transect"))
    section.add_argument("--number", type=int, help="Inline, crossline or 1-based SEG-Y trace number.")
    section.add_argument("--start", nargs=2, type=float, metavar=("LON", "LAT"))
    section.add_argument("--end", nargs=2, type=float, metavar=("LON", "LAT"))
    section.add_argument("--max-traces", type=int, default=320)
    section.add_argument("--max-samples", type=int, default=400)
    section.add_argument("--sample-number", type=int, help="Read one exact 1-based sample across selected traces.")
    section.add_argument("--api", action="append", type=_api, default=[])
    section.add_argument("--horizontal-grid", type=Path, help="Verified NOAA NADCON grid for NAD27 transects.")


def _axis(labels):
    if not labels:
        return None
    result = {"count": len(labels), "first": labels[0], "last": labels[-1], "step": None}
    if len(labels) > 1:
        step = labels[1] - labels[0]
        if all(b - a == step for a, b in zip(labels, labels[1:])):
            result["step"] = step
        else:
            result["labels"] = labels
    return result


def _vertical(volume):
    return {key: volume["vertical"].get(key) for key in ("domain", "unit", "datum", "time_reference")}


def _volume_summary(volume):
    source_fields = ("source_url", "source_member", "navigation_url", "navigation_line")
    fields = ("id", "survey_id", "label", "kind", "trace_count", "live_trace_count", "sample_count", "modes",
              "trace_spacing_m", *source_fields)
    start, step = volume["sample_start"], volume["sample_step"]
    return {
        **{key: volume.get(key) for key in fields},
        "vertical": _vertical(volume), "has_spatial_coordinates": volume["map_available"],
        "first_sample_value": start, "last_sample_value": start + (volume["sample_count"] - 1) * step,
        "sample_step": step, "inline_axis": _axis(volume["inlines"]), "crossline_axis": _axis(volume["crosslines"]),
    }


def _selection(args):
    if args.mode in {"inline", "crossline", "trace"}:
        if args.number is None or not -(2**31) <= args.number < 2**31:
            raise ValueError("Supply an integer --number for inline, crossline or trace selection.")
    elif args.number is not None:
        raise ValueError("--number applies to inline, crossline or trace selection.")
    if args.mode == "transect":
        if not all(point and -180 <= point[0] <= 180 and -90 <= point[1] <= 90 for point in (args.start, args.end)):
            raise ValueError("A transect needs --start and --end in WGS84 longitude latitude order.")
    elif args.start is not None or args.end is not None:
        raise ValueError("--start and --end apply to transect selection.")
    if not 2 <= args.max_traces <= 640 or not 2 <= args.max_samples <= 800:
        raise ValueError("--max-traces must be 2 to 640 and --max-samples must be 2 to 800.")
    if len(args.api) > 40:
        raise ValueError("Request at most 40 API well numbers.")


def _section(args, data_dir, seismic_dir):
    from spatial.seismic_section import summarize_section

    _selection(args)
    volume = read_volume(seismic_dir, args.volume_id)
    if volume is None:
        raise ResearchDataError(f"Local seismic volume is unavailable or its index no longer matches: {args.volume_id}.")
    query = {key: getattr(args, key) for key in ("volume_id", "mode", "number", "start", "end", "sample_number",
                                                 "max_traces", "max_samples", "api") if getattr(args, key) is not None}
    result, section = summarize_section(
        seismic_dir / "volumes" / args.volume_id, volume, mode=args.mode, number=args.number, start=args.start,
        end=args.end, max_traces=args.max_traces, max_samples=args.max_samples, sample_number=args.sample_number,
        grid_path=args.horizontal_grid or data_dir / "unzipped" / "us_noaa_conus.tif",
    )
    vertical = _vertical(volume)
    warnings = []
    if result["missing_trace_count"] or result["non_live_trace_count"]:
        warnings.append("Some section positions have missing or non-live traces.")
    if not result["position_with_coordinates_count"]:
        warnings.append("Section coordinates are unavailable.")
    if vertical["domain"] == "unknown":
        warnings.append("The vertical domain is unknown. Axis values are sample indices.")
    elif not vertical["datum"]:
        warnings.append("The seismic vertical datum is unknown.")
    if vertical["domain"] == "time" and not vertical["time_reference"]:
        warnings.append("The seismic time reference is unknown.")

    datasets = []
    ties = []
    if args.api:
        from spatial.seismic_ties import well_ties

        ties, datasets, tie_warnings = well_ties(data_dir, list(dict.fromkeys(args.api)), volume, section)
        warnings.extend(tie_warnings)
    if read_volume(seismic_dir, args.volume_id) != volume:
        raise ResearchDataError("The local seismic publication changed during the query. Retry the selection.")
    summary = _volume_summary(volume)
    result.update(volume_id=args.volume_id, survey_id=volume["survey_id"], volume_trace_count=volume["trace_count"],
                  mode=args.mode, number=args.number,
                  source_url=summary["source_url"], source_member=summary["source_member"],
                  navigation_url=summary["navigation_url"], navigation_line=summary["navigation_line"],
                  vertical=vertical, well_ties=ties)
    return query, result, datasets, warnings


def run(args, data_dir, envelope):
    seismic_dir = data_dir / "seismic"
    if args.action == "volumes":
        all_volumes = local_volumes(seismic_dir)
        items = [_volume_summary(volume) for volume in all_volumes
                 if args.survey is None or volume["survey_id"] == args.survey]
        data = {"status": "available" if all_volumes else "unavailable", "items": items, "total_count": len(items)}
        query, datasets = {"survey": args.survey}, []
        source, count = "seismic/volumes", len(all_volumes)
        warnings = [] if all_volumes else ["No verified local seismic volume indexes are available."]
    else:
        query, data, datasets, warnings = _section(args, data_dir, seismic_dir)
        source, count = f"seismic/volumes/{args.volume_id}/data.sgy", data["volume_trace_count"]

    result = envelope(
        f"seismic.{args.action}", query, data, data_dir=data_dir, datasets=datasets,
        source_family="Local indexed SEG-Y publications", join_identifier="Volume ID and exact API for optional well ties",
        warnings=warnings, units={"distance_m": "m", "measured_depth_ft": "ft"},
    )
    result["provenance"]["datasets"].append(source)
    result["coverage"].append({"source": source, "family": "seismic", "required": args.action == "section",
                               "record_count": count, "status": data.get("status", "available")})
    return result, 0
