"""Numeric Gulf grid statistics and heatmap weights on the desktop's basis."""

from bisect import bisect_left
from collections import defaultdict
from math import floor, isfinite
from statistics import median


PRODUCTS = {"oil_bbl": "bbl", "gas_mcf": "Mcf", "water_bbl": "bbl"}
_ADDITIVE = {
    "monthly_oil_bbl", "monthly_gas_mcf", "cumulative_oil_bbl", "cumulative_gas_mcf",
    "workover_count", "workover_application_count", "abandonment_cost_usd", *PRODUCTS,
}
_CATEGORICAL = {
    "records", "wells", "operator", "production_status", "reported_status", "subsea_completion_type",
    "last_producing_month", "latest_operation_type", "latest_operation_date", "abandonment_cost_effective_date",
}
_ANSWERS = {"h2s_ever_yes", "h2s_latest_response"}
_CONCENTRATIONS = {"h2s_value", "co2_value"}
_STATISTICS = ("count", "sum", "mean", "min", "max", "median", "percent")
_GRID_CRS = "+proj=laea +lat_0=27 +lon_0=-90 +datum=WGS84 +units=m"


def statistics(metric, heatmap):
    if metric in _ADDITIVE:
        return ("sum", "count")
    if heatmap or metric in _CATEGORICAL:
        return ("count",)
    if metric in _ANSWERS:
        return ("percent", "count")
    if metric in _CONCENTRATIONS:
        return ("max", "median", "count")
    return ("mean", "min", "max", "median", "count")


def register(parser, *, history=False):
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--grid-km", type=int, choices=(5, 10, 25), help="Aggregate equal-area square cells")
    mode.add_argument("--heatmap", action="store_true", help="Return numerical heatmap weights")
    parser.add_argument("--statistic", choices=_STATISTICS)
    parser.add_argument("--minimum-known", type=int, help="Hide cells below this contributor count when greater than 1")
    parser.add_argument("--scale", choices=("fixed", "quantile", "linear") if history else ("quantile", "linear"))


def options(args, metric, *, history=False):
    if not (args.grid_km or args.heatmap):
        if any(value is not None for value in (args.statistic, args.minimum_known, args.scale)):
            raise ValueError("Choose --grid-km or --heatmap with spatial aggregation options")
        return None
    if args.heatmap and (args.minimum_known is not None or args.scale is not None):
        raise ValueError("--minimum-known and --scale apply to --grid-km only")
    if args.minimum_known is not None and not 1 <= args.minimum_known <= 100000:
        raise ValueError("--minimum-known must be between 1 and 100000")
    allowed = statistics(metric, args.heatmap)
    if args.statistic is not None and args.statistic not in allowed:
        raise ValueError(f"{metric} supports these statistics: {', '.join(allowed)}")
    return {
        "metric": metric, "statistic": args.statistic or allowed[0], "km": args.grid_km,
        "minimum_known": args.minimum_known or 1, "scale": args.scale or ("fixed" if history else "quantile"),
        "page": args.page, "page_size": args.page_size,
    }


def _numeric(value, statistic):
    if statistic == "percent":
        return {"yes": 100, "no": 0}.get(value)
    return value if type(value) in (int, float) and isfinite(value) else None


def _aggregate(values, statistic):
    if not values:
        return None
    if statistic == "median":
        return median(values)
    if statistic == "min":
        return min(values)
    if statistic == "max":
        return max(values)
    total = sum(values)
    return total if statistic == "sum" else total / len(values)


def _breaks(values, scale, fixed):
    if scale == "fixed":
        return fixed
    if not values:
        return []
    values.sort()
    low, high = values[0], values[-1]
    edges = {low + (high - low) * p / 5 if scale == "linear" else values[(len(values) * p - 1) // 5]
             for p in range(1, 5)}
    return sorted(value for value in edges if value < high)


def _cells(rows, values, km, minimum_known, statistic):
    from pyproj import Transformer

    transformer = Transformer.from_crs("EPSG:4326", _GRID_CRS, always_xy=True)
    eastings, northings = transformer.transform(
        [row["longitude"] for row in rows], [row["latitude"] for row in rows],
    )
    buckets = defaultdict(list)
    unprojectable = 0
    size = km * 1000
    for record, east, north, value in zip(rows, eastings, northings, values, strict=True):
        if isfinite(east) and isfinite(north):
            # Include points on the lower cell edges despite projection roundoff.
            col, row = floor((east + 1e-8) / size), floor((north + 1e-8) / size)
            record["grid_cell_id"] = f"C{col}R{row}"
            buckets[col, row].append(value)
        else:
            record["grid_cell_id"] = None
            unprojectable += 1
    cells = []
    for (column, row), samples in sorted(buckets.items()):
        known = [value for value in samples if value is not None]
        if minimum_known == 1 or len(known) >= minimum_known:
            cells.append({
                "id": f"C{column}R{row}", "column": column, "row": row, "records": len(samples),
                "known": len(known), "value": len(samples) if statistic == "count" else _aggregate(known, statistic),
            })
    return cells, len(buckets) - len(cells), unprojectable


def summarize(rows, *, metric, unit, statistic, km, minimum_known, scale, page, page_size,
              value_key="metric_value", volume_scale=1):
    records = len(rows)
    values = [1] * records if statistic == "count" else [_numeric(row.get(value_key), statistic) for row in rows]
    unit = "" if statistic == "count" else "%" if statistic == "percent" else unit
    result = {"metric": metric, "statistic": statistic, "unit": unit, "records": records,
              "page": page, "page_size": page_size}
    start = (page - 1) * page_size
    end = start + page_size
    base = (10000 if metric == "gas_mcf" else 1000) * volume_scale
    if km:
        cells, excluded, unprojectable = _cells(rows, values, km, minimum_known, statistic)
        fixed = [1, 5, 20, 100] if statistic == "count" else [0, base, base * 10, base * 100]
        edges = _breaks([cell["value"] for cell in cells if cell["value"] is not None], scale, fixed)
        for cell in cells[start:end]:
            cell["band"] = bisect_left(edges, cell["value"]) if cell["value"] is not None else None
        return {"grid": {**result, "km": km, "cell_area_km2": km ** 2, "scale": scale, "edges": edges,
                         "minimum_known": minimum_known, "cell_count": len(cells), "excluded_cells": excluded,
                         "unprojectable_records": unprojectable, "cells": cells[start:end]}}

    reference = base * 80 if statistic == "sum" else None
    positive = [(row, value) for row, value in zip(rows, values, strict=True) if value is not None and value > 0]
    if statistic == "sum" and metric not in PRODUCTS:
        ordered = sorted(value for _, value in positive)
        reference = ordered[len(ordered) * 9 // 10] if ordered else 1
    contributions = []
    total_weight = 0.0
    count_weight = 1 if metric == "records" else 0.12
    for index, (row, value) in enumerate(positive):
        weight = count_weight if statistic == "count" else value / reference
        total_weight += weight
        if start <= index < end:
            entry = {
                "id": row["api"] if "api" in row else row["id"], "value": value, "weight": weight,
                "longitude": row["longitude"], "latitude": row["latitude"],
            }
            if "event" in row:
                entry["event"] = row["event"]
            if row.get("event_date") is not None:
                entry["event_date"] = row["event_date"]
            contributions.append(entry)
    return {"heatmap": {**result, "reference": reference, "total_weight": total_weight,
                        "weight_count": len(positive), "weights": contributions}}
