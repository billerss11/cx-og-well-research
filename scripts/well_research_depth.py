"""Measured-depth inspection and nominal MSL spacing, using published stations only."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from sys import float_info

import numpy as np

from spatial.crossings import TangentPlane
from well_research_core import dataset_columns
from well_research_current import _resolve_fields, ResearchDataError
from well_research_msl import screen_wells, survey_version
from well_research_queries import casing_analysis
from well_research_sources import Sources


def exact_api(value):
    if not re.fullmatch("[0-9]{12}", value):
        raise ValueError("Expected an exact 12-digit API")
    return value


def register(well, fields):
    depth = well.add_parser("casing-at-depth", help="Inspect one APD or WAR schedule at MD or survey TVD.")
    depth.add_argument("api", type=exact_api)
    depth.add_argument("--source", choices=["apd", "war"], required=True)
    depth.add_argument("--version", type=int, default=1, help="1 = latest snapshot for this source")
    depth.add_argument("--units", choices=["feet", "meters"], default="feet")
    depth.add_argument("--assume-top", type=float, help="Optional MD only for rows missing the top")
    selector = depth.add_mutually_exclusive_group(required=True)
    selector.add_argument("--md", type=float)
    selector.add_argument("--tvd", type=float)
    spacing = fields.add_parser("spacing", help="Minimum pairwise separation or nearest paths at a reference MD.")
    spacing.add_argument("reference", type=exact_api)
    spacing.add_argument("--api", action="append", type=exact_api, help="Neighbor API. Repeat to rank several.")
    spacing.add_argument("--field", action="append", help="Select a field by code or unique name. With --api, check membership only.")
    spacing.add_argument("--md", type=float, help="Reference MD in ft. Omit to search full surveyed lengths.")
    spacing.add_argument("--strict", action="store_true", help="Only use strictly screened MSL surveys")


def _snap_endpoint(depth, axis):
    for boundary in (axis[0], axis[-1]):
        if abs(depth - boundary) <= 2 * float_info.epsilon * max(1, abs(boundary)):
            return boundary
    return depth


def _survey_depth(md, tvd, stations):
    if len(stations) < 2:
        return md, None, "missing_survey"
    points = np.array(stations, dtype=float)
    if not np.all(np.isfinite(points)) or not np.all(np.diff(points[:, 0]) > 0):
        return md, None, "invalid_stations"
    x, y = points.T
    if tvd is not None:
        if not np.all(np.diff(y) > 0):
            return None, None, "ambiguous_tvd"
        tvd = _snap_endpoint(tvd, y)
        if not y[0] <= tvd <= y[-1]:
            return None, None, "outside_survey"
        match = np.flatnonzero(np.abs(y - tvd) < 0.001)
        md = x[match[0]] if match.size else np.interp(tvd, y, x)
    md = _snap_endpoint(md, x)
    if not x[0] <= md <= x[-1]:
        return float(md), None, "outside_survey"
    match = np.flatnonzero(np.abs(x - md) < 0.001)
    if match.size:
        return float(md), float(y[match[0]]), "station"
    return float(md), float(np.interp(md, x, y)), "interpolated"


def inspect_depth(args, data_dir, envelope):
    if args.version <= 0 or any(v is not None and (not math.isfinite(v) or v < 0)
                                for v in (args.md, args.tvd, args.assume_top)):
        raise ValueError("Use a positive version and finite, nonnegative depths")
    report = casing_analysis(data_dir, args.api, args.source, args.version, args.units)
    if not report:
        raise ResearchDataError("Requested casing version unavailable for this API and source")
    stations = []
    columns = {name.casefold() for name in dataset_columns(data_dir, "azimuth")}
    if {"api number", "md", "tvd"} <= columns:
        # Match the desktop plot's station eligibility in published surveys.
        criteria = "isfinite(MD) AND isfinite(TVD)"
        if {"easting", "northing"} <= columns:
            criteria += " AND isfinite(easting) AND isfinite(northing)"
        rows = Sources(data_dir)._rows(
            f'SELECT MD, TVD FROM read_parquet(?) WHERE "API Number"=? AND {criteria} ORDER BY MD',
            [str(data_dir / "df_azimuth.parquet"), args.api])
        stations = [(row["MD"], row["TVD"]) for row in rows]
    scale = 0.3048 if args.units == "meters" else 1.0
    md, tvd, status = _survey_depth(
        args.md / scale if args.md is not None else None,
        args.tvd / scale if args.tvd is not None else None, stations)
    md = md * scale if md is not None else None
    tvd = tvd * scale if tvd is not None else None
    problems = {p["row_index"]: p["issues"] for p in report["validation"]["problems"]}
    active, excluded, assumptions = [], [], []
    for index, row in enumerate(report.pop("rows")):
        issues = list(problems.get(index, []))
        top, bottom = row["top_depth"], row["bottom_depth"]
        assumed = "missing_top_depth" in issues and args.assume_top is not None
        if assumed:
            issues.remove("missing_top_depth")
            top = args.assume_top
            if bottom is not None and bottom <= top:
                issues.append("invalid_depth_order")
        if issues:
            excluded.append({"row_index": index, "issues": issues, "row": row})
            continue
        if assumed:
            assumptions.append(index)
        if md is None:
            continue
        eps = 2 * float_info.epsilon * max(1, md / scale) * scale
        if top <= md + eps and md - eps <= bottom:
            shoe_tvd = _survey_depth(bottom / scale, None, stations)[1]
            active.append(dict(row, row_index=index, effective_top=top, assumed_top=assumed,
                               at_shoe=bool(abs(md-bottom) <= eps),
                               survey_shoe_tvd=shoe_tvd * scale if shoe_tvd is not None else None))
    active.sort(key=lambda row: -row["casing_size_source"])
    report.update(api=args.api, md=md, tvd=tvd, survey_status=status, excluded=excluded,
                  active_rows=active if md is not None else None, assumed_top_rows=assumptions,
                  active_count=len(active) if md is not None else None)
    warnings = []
    if tvd is None:
        warnings.append(f"Survey conversion unavailable ({status}). No extrapolation.")
    if assumptions:
        warnings.append("Assumed tops apply only to this query. Original top depths remain null.")
    if excluded:
        warnings.append("Unresolved rows are excluded. The active count may be incomplete.")
    return envelope("well.casing-at-depth", vars(args), report, data_dir=data_dir,
                    datasets=["azimuth", "war_main", "war_tubular", "war_tubular_prop"] if args.source == "war"
                    else ["azimuth", "apd_main", "apd_casing_intervals", "apd_casing_sections"],
                    source_family="Dated WAR inventory or APD plan and Azimuth survey", warnings=warnings,
                    join_identifier="API and source record ID. Inclusive MD bounds, one result per schedule row.",
                    units={"depths": args.units, "casing_size_source": "in"}), 0


def _divide(a, b):
    return np.divide(a, b, out=np.zeros_like(a), where=b > 0)


def _dot(a, b):
    return np.einsum("...i,...i->...", a, b)


def _closest(a, b):
    """Minimize distance between every pair of straight segments in bounded batches.

    Columns are east, south, MSL depth (m), MD (ft). Zero-length segments are points.
    """
    q = b[None, :-1, :3]
    v = np.diff(b[:, :3], axis=0)[None, :, :]
    vv = _dot(v, v)
    best = math.inf
    size = max(1, 65536 // len(b))
    for start in range(0, len(a) - 1, size):
        block = a[start:start + size + 1]
        u = np.diff(block[:, :3], axis=0)[:, None, :]
        w = block[:-1, None, :3] - q
        uu, uv, uw, vw = _dot(u, u), _dot(u, v), _dot(u, w), _dot(v, w)
        det = uu * vv - uv * uv
        s = _divide(uv * vw - vv * uw, np.where(det > np.finfo(float).eps * uu * vv, det, 0)).clip(0, 1)
        t = _divide(uv * s + vw, vv).clip(0, 1)
        s = np.where((t == 0) | (t == 1), _divide(uv * t - uw, uu).clip(0, 1), s)
        d = w + u * s[..., None] - v * t[..., None]
        sq = _dot(d, d)
        i, j = np.unravel_index(sq.argmin(), sq.shape)
        if sq[i, j] < best:
            best = sq[i, j]
            first = block[i] + s[i, j] * (block[i + 1] - block[i])
            second = b[j] + t[i, j] * (b[j + 1] - b[j])
    return first, second


def spacing(args, data_dir, envelope):
    if args.md is not None and (not math.isfinite(args.md) or args.md < 0):
        raise ValueError("Reference MD must be finite and nonnegative")
    source = Sources(data_dir)
    selected = {args.reference, *(args.api or [])}
    if args.field:
        fields, missing = _resolve_fields(data_dir, args.field)
        if missing:
            raise ValueError(f"Unknown or ambiguous fields: {missing}")
        registered = {row["api"] for row in source._rows(
            "SELECT API_WELL_NUMBER api FROM read_parquet(?) WHERE trim(FIELD) IN (SELECT unnest(?))",
            [str(data_dir / "df_boreholes.parquet"), fields])}
        if not selected <= registered:
            raise ValueError("An API is outside the selected fields. Verify membership or omit --field.")
        if not args.api:
            selected = registered
    if not 2 <= len(selected) <= 800:
        raise ValueError("Select 2 to 800 distinct APIs, including the reference, with --api or --field")
    apis = sorted(selected)
    before = survey_version(data_dir)
    checks = screen_wells(data_dir, apis)
    excluded, paths, heads = {}, {}, {}
    for api in apis:
        check = checks.get(api)
        if not check or check.rkb_ft is None:
            excluded[api] = check.status if check else "unknown_api"
        elif args.strict and check.display_level != "strict":
            excluded[api] = "estimated_msl"
    valid = [api for api in apis if api not in excluded]
    if valid:
        stations = source._rows("""
            SELECT "API Number" AS api, MD, TVD, Longitude_WGS84 lon, Latitude_WGS84 lat
            FROM read_parquet(?) WHERE "API Number" IN (SELECT unnest(?)) ORDER BY api, MD
        """, [str(data_dir / "df_azimuth.parquet"), valid])
        grouped = defaultdict(list)
        for row in stations:
            grouped[row["api"]].append((row["MD"], row["TVD"], row["lon"], row["lat"]))
        for api in valid:
            values = np.array(grouped[api], dtype=float)
            if (len(values) < 2 or not np.isfinite(values).all() or not np.all(np.diff(values[:, 0]) > 0)
                    or (np.abs(values[:, 2:]) > [180, 90]).any()):
                excluded[api] = "invalid_stations"
            else:
                paths[api] = values
        for row in source._rows("""
            SELECT API_WELL_NUMBER api, SURF_LONGITUDE_WGS84 lon, SURF_LATITUDE_WGS84 lat
            FROM read_parquet(?) WHERE API_WELL_NUMBER IN (SELECT unnest(?))
            AND SURF_LONGITUDE_WGS84 BETWEEN -180 AND 180 AND SURF_LATITUDE_WGS84 BETWEEN -90 AND 90
        """, [str(data_dir / "df_boreholes.parquet"), valid]):
            heads[row["api"]] = row["lon"], row["lat"]
    if before != survey_version(data_dir):
        raise ResearchDataError("Survey changed while reading spacing inputs")
    ref = args.reference
    rows = []
    warnings = ["Straight segments between surveyed stations only. Shared sections can give zero. "
                "Survey uncertainty is excluded. These distances cannot establish collision clearance."]
    if ref in excluded:
        warnings.append(f"Reference survey excluded: {excluded[ref]}")
    else:
        plane = TangentPlane(tuple(paths[ref][0, 2:]) * 2)
        for api, path in paths.items():
            md, tvd, lon, lat = path.T
            xyz = plane.project(lon, lat, (tvd - checks[api].rkb_ft) * 0.3048)
            # TangentPlane uses an east, vertical, south convention.
            paths[api] = np.column_stack((xyz[:, 0], xyz[:, 2], xyz[:, 1], md))
            if api in heads:
                heads[api] = plane.project(*heads[api], 0.)
        a = paths.pop(ref)
        if args.md is not None:
            if not a[0, 3] <= args.md <= a[-1, 3]:
                raise ValueError(f"MD must be within surveyed range {a[0, 3]} to {a[-1, 3]} ft")
            point = [np.interp(args.md, a[:, 3], col) for col in a.T]
            a = np.array([point, point])
        for api, b in paths.items():
            p, q = _closest(a, b)
            d = p[:3] - q[:3]
            rows.append({"api": api, "reference_md_ft": p[3], "neighbor_md_ft": q[3],
                         "reference_msl_depth_m": p[2], "neighbor_msl_depth_m": q[2],
                         "distance_m": np.linalg.norm(d), "horizontal_m": np.linalg.norm(d[:2]),
                         "vertical_m": abs(d[2]), "wellhead_m": np.linalg.norm(heads[api] - heads[ref])
                         if api in heads and ref in heads else None})
        rows.sort(key=lambda r: (r["distance_m"], r["api"]))
    data = {"reference": ref, "mode": "reference_md" if args.md is not None else "closest_approach",
            "rows": rows, "excluded": excluded, "surveys": {api: c._asdict() for api, c in checks.items()}}
    return envelope("fields.spacing", vars(args), data, data_dir=data_dir, datasets=["boreholes", "azimuth", "points"],
                    source_family="BSEE WGS84 survey stations and header elevations", warnings=warnings,
                    join_identifier="12-digit API. Reference tangent plane and nominal MSL depth = TVD minus RKB.",
                    units={"distances": "m", "md": "ft", "rkb_ft": "ft"}), 0
