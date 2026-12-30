"""Filter and summarize one row per API before applying any display limits."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from math import isfinite
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

import well_research_gulf_spatial as gulf_spatial
from well_research_h2s import H2S_DATASETS, H2S_FLAGS, H2S_SOURCE


Metric = Literal[
    "monthly_oil_bbl", "monthly_gas_mcf", "cumulative_oil_bbl", "cumulative_gas_mcf",
    "last_producing_month", "months_since_last_production", "zero_activity_months",
    "production_status", "reported_status", "subsea_completion_type", "operator",
    "total_md_ft", "tvd_ft", "max_inclination_deg", "horizontal_displacement_m",
    "max_casing_diameter_in", "workover_count", "workover_application_count", "latest_operation_date", "latest_operation_type",
    "h2s_history", "h2s_ever_yes", "h2s_latest_response", "h2s_value", "co2_value", "temperature_f", "pressure_psi",
    "water_depth_ft", "depth_m", "elevation_m", "slope_deg", "temporary_abandonment_days",
    "abandonment_cost_usd", "abandonment_cost_effective_date",
]
Scenario = Literal["p50", "p70", "p90", "deterministic"]
H2sFocus = Literal["known", "yes", "war", "narrative", "chemistry"]
_TERRAIN_UNITS = {"water_depth_ft": "ft", "depth_m": "m", "elevation_m": "m", "slope_deg": "°"}
_CATEGORICAL = {
    "production_status", "reported_status", "subsea_completion_type", "operator",
    "last_producing_month", "latest_operation_date", "latest_operation_type",
    "h2s_ever_yes", "h2s_latest_response", "abandonment_cost_effective_date",
}


class GulfAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)
    metric: Metric = "months_since_last_production"
    cutoff_month: str | None = Field(default=None, pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    scenario: Scenario = "p50"
    operator: str | None = Field(default=None, min_length=1, max_length=256)
    production_status: Literal["producing", "inactive", "unknown"] | None = None
    subsea_completion_type: str | None = Field(default=None, min_length=1, max_length=256)
    h2s: Literal[
        "ever_yes", "latest_yes", "latest_no", "conflict", "unknown", "no_response",
        "measured", "not_measured", "uncertain", "measurement_conflict", "undated",
    ] | None = None
    depth_source: Literal["reported", "terrain"] = "reported"
    min_depth_m: float | None = Field(default=None, ge=0)
    max_depth_m: float | None = Field(default=None, ge=0)
    min_slope_deg: float | None = Field(default=None, ge=0, le=90)
    max_slope_deg: float | None = Field(default=None, ge=0, le=90)
    gas_unit: Literal["ppm", "%", "mol%"] | None = None
    h2s_focus: H2sFocus | None = None

    @model_validator(mode="after")
    def ordered_ranges(self) -> "GulfAnalysis":
        if self.metric == "h2s_history":
            if self.model_dump(exclude_defaults=True, exclude={"metric", "cutoff_month", "h2s_focus"}):
                raise ValueError("H₂S history uses the geographic selection, cutoff month and evidence filter only")
        elif self.h2s_focus:
            raise ValueError("--h2s-focus requires --metric h2s_history")
        for low, high in ((self.min_depth_m, self.max_depth_m), (self.min_slope_deg, self.max_slope_deg)):
            if low is not None and high is not None and low > high:
                raise ValueError("Minimum must not exceed maximum")
        return self


def _depth(row: dict, source: str) -> float | None:
    if source == "terrain":
        return row["depth_m"]
    value = row["water_depth_ft"]
    return value * 0.3048 if value is not None and value >= 0 else None


def _in_range(value: float | None, low: float | None, high: float | None) -> bool:
    return (low is None or (value is not None and value >= low)) and (
        high is None or (value is not None and value <= high)
    )


def _matches(row: dict, options: GulfAnalysis) -> bool:
    data = row["engineering"]
    if options.operator and (data.get("operator") or "unknown").casefold() != options.operator.casefold():
        return False
    if options.production_status and data.get("production_status") != options.production_status:
        return False
    if options.subsea_completion_type and (data.get("subsea_completion_type") or "unknown") != options.subsea_completion_type:
        return False
    if options.h2s:
        latest = data.get("h2s_latest_response") or "unknown"
        if options.h2s == "ever_yes":
            if data.get("h2s_ever_yes") is not True:
                return False
        elif options.h2s == "no_response":
            if data.get("h2s_response_status") != "no_response":
                return False
        elif options.h2s in ("measured", "not_measured", "uncertain", "measurement_conflict", "undated"):
            if data.get("h2s_measurement_status") != options.h2s.removeprefix("measurement_"):
                return False
        elif latest != options.h2s.removeprefix("latest_"):
            return False
    return _in_range(row["comparison_depth_m"], options.min_depth_m, options.max_depth_m) and _in_range(
        row["slope_deg"], options.min_slope_deg, options.max_slope_deg
    )


def _value(row: dict, metric: str, unit: str):
    if metric in _TERRAIN_UNITS:
        return row[metric]
    data = row["engineering"]
    if metric in ("h2s_value", "co2_value") and data.get(metric.replace("_value", "_unit")) != unit:
        return None
    value = data.get(metric)
    if value is None or value == "" or value == "unknown":
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    return value if isinstance(value, str) or isfinite(value) else None


def _summarize(rows: list[dict], categorical: bool) -> dict:
    """Assign each well one quantile or category. Unknown is never part of a numeric range."""
    values = [row["metric_value"] for row in rows if row["metric_value"] is not None]
    bins = []
    indices, edges = {}, []
    stats = {"known": len(values), "unknown": len(rows) - len(values)}
    if categorical:
        counts = Counter(values)
        categories = sorted(counts, key=lambda key: (-counts[key], key))
        bins = [{"category": key} for key in categories[:6]]
        if len(categories) > 6:
            bins.append({"other": True})
        indices = {key: i for i, key in enumerate(categories[:6])}
    elif values:
        low, high = min(values), max(values)
        stats.update(minimum=low, maximum=high, mean=sum(values) / len(values))
        # Use observed quantile boundaries so sparse, heavily skewed data stay legible.
        ordered = sorted(values)
        edges = sorted({ordered[(len(ordered) * p - 1) // 5] for p in range(1, 6)})
        bins = [{"upper": edge} for edge in edges]

    for bucket in bins:
        bucket["count"] = 0
    for row in rows:
        value = row["metric_value"]
        if value is None:
            row["metric_class"] = -1
            continue
        index = indices.get(value, 6) if categorical else bisect_left(edges, value)
        row["metric_class"] = index
        bins[index]["count"] += 1
    return {**stats, "bins": bins}


def _comparison(rows: list[dict]) -> dict:
    """Mutually exclusive exclusions for the depth vs time since production comparison."""
    excluded = Counter()
    boundaries = [50, 200, 1000, 2000]
    bands = [{"min_m": low, "max_m": high, "count": 0, "months": 0}
             for low, high in zip([0, *boundaries], [*boundaries, None])]
    depth_sum, month_sum = 0.0, 0
    for row in rows:
        depth = row["comparison_depth_m"]
        months = row["engineering"].get("months_since_last_production")
        if depth is None or months is None:
            reason = "both" if depth is None and months is None else "depth" if depth is None else "production"
            excluded[reason] += 1
        else:
            band = bands[bisect_right(boundaries, depth)]
            band["count"] += 1
            band["months"] += months
            depth_sum += depth
            month_sum += months
    n = len(rows) - sum(excluded.values())
    for band in bands:
        months = band.pop("months")
        band["mean_months"] = months / band["count"] if band["count"] else None
    return {
        "paired": n, "missing_depth": excluded["depth"], "missing_production": excluded["production"],
        "missing_both": excluded["both"],
        "mean_depth_m": depth_sum / n if n else None, "mean_months": month_sum / n if n else None,
        "bands": bands,
    }


def _h2s_category(flags: dict) -> str | None:
    if flags["known"]:
        return "h2s_both" if flags["yes"] else "h2s_known"
    if flags["yes"]:
        return "h2s_yes"
    if flags["war"] or flags["narrative"] or flags["chemistry"]:
        return "h2s_text"
    if flags["apd"] or flags["apm"]:
        return "h2s_filing"
    return None


def analyze_h2s(rows: list[dict], options: GulfAnalysis, history: dict) -> tuple[list[dict], dict]:
    counts = dict.fromkeys(H2S_FLAGS, 0)
    empty = dict.fromkeys(H2S_FLAGS, False)
    matched = []
    for row in rows:
        flags = history["wells"].get(row["api"], empty)
        for key in H2S_FLAGS:
            counts[key] += int(flags[key])
        if options.h2s_focus and not flags[options.h2s_focus]:
            continue
        row["engineering"] = {f"h2s_{key}": value for key, value in flags.items()}
        row["metric_value"] = _h2s_category(flags)
        matched.append(row)
    return matched, {
        **{key: value for key, value in history.items() if key not in {"wells", "records"}},
        "metric": options.metric, "unit": "", "units": {"activation_tvd_ft": "ft"},
        "filters": options.model_dump(include={"metric", "cutoff_month", "h2s_focus"}, exclude_none=True),
        "sources": {"h2s_history": H2S_SOURCE},
        "population": len(rows), "matching": len(matched), "h2s_counts": counts,
        **_summarize(matched, categorical=True),
    }


def analyze_wells(rows: list[dict], options: GulfAnalysis, metrics: dict, *, bhp_metric=False) -> tuple[list[dict], dict]:
    names = _metric_bhp(metrics) if bhp_metric else {}
    data = {record["api_well_number"]: record for record in metrics["rows"]}
    if len(data) != len(metrics["rows"]):
        raise ValueError("The engineering results contain duplicate well identifiers")
    metric = names.get(options.metric, options.metric)
    unit = _TERRAIN_UNITS.get(metric, metrics["units"].get(metric, ""))
    if metric in ("h2s_value", "co2_value"):
        unit = options.gas_unit or ("ppm" if metric == "h2s_value" else "%")
    matched = []
    for row in rows:
        row["engineering"] = data.get(row["api"], {})
        row["comparison_depth_m"] = _depth(row, options.depth_source)
        if _matches(row, options):
            row["metric_value"] = _value(row, metric, unit)
            matched.append(row)
    sources = dict(metrics["sources"])
    sources.update(dict.fromkeys(("depth_m", "elevation_m", "slope_deg"), "Native wellhead cell (see source, row and col)"))
    summary = {
        **{key: value for key, value in metrics.items() if key != "rows"},
        "metric": metric, "unit": unit, "filters": options.model_dump(exclude_none=True),
        "population": len(rows), "matching": len(matched),
        "units": {**metrics["units"], **_TERRAIN_UNITS, "comparison_depth_m": "m"},
        "sources": sources,
        "comparison": _comparison(matched),
        **_summarize(matched, metric in _CATEGORICAL),
    }
    return matched, summary


def _metric_bhp(metrics):
    from well_research_bhp import bhp_metric_values

    names = {
        "pressure_psi": "pressure_kpa_abs", "temperature_f": "temperature_c",
        "pressure_test_depth_ft": "pressure_test_depth_m", "pressure_test_md_ft": "pressure_test_md_m",
        "pressure_test_tvd_ft": "pressure_test_tvd_m",
    }
    source_units = {key: metrics["units"][key] for key in names}
    metrics["units"] = dict(metrics["units"])
    metrics["sources"] = dict(metrics["sources"])
    for key, name in names.items():
        metrics["units"][name] = {"psia": "kPa(a)", "°F": "°C", "ft": "m"}[source_units[key]]
        if key in metrics["sources"]:
            metrics["sources"][name] = metrics["sources"][key]
    for row in metrics["rows"]:
        values = bhp_metric_values(row, source_units)
        row.update({name: values.get(key, {}).get("value") for key, name in names.items()})
    return names


def register(wells, api_type):
    from pathlib import Path

    from well_research_spatial import _bounds, _points, TERRAIN_MODES

    wells.add_parser("indicator-options", help="Available metrics, operators and completion types")
    for action in ("indicators", "indicator-evidence"):
        parser = wells.add_parser(action, help="Gulf well metrics or dated evidence for the same selection")
        parser.add_argument("--api", action="append", type=api_type)
        parser.add_argument("--field", type=str.upper)
        parser.add_argument("--block", type=str.upper)
        parser.add_argument("--location", choices=["surface", "bottom"], default="surface")
        _bounds(parser)
        _points(parser)
        parser.add_argument("--center", nargs=2, type=float, metavar=("LON", "LAT"))
        parser.add_argument("--radius-m", type=float)
        parser.add_argument("--segment", type=int)
        parser.add_argument("--pipelines-gdb", type=Path)
        parser.add_argument("--corridor-m", type=float)
        parser.add_argument("--wellhead-api", type=api_type)
        parser.add_argument("--geometry", choices=["surface", "bottom", "trajectory"],
                            help="Position tested against the shape. Defaults to --location.")
        parser.add_argument("--metric", choices=get_args(Metric), default="months_since_last_production")
        parser.add_argument("--cutoff-month", help="YYYY-MM, inclusive")
        parser.add_argument("--scenario", choices=get_args(Scenario), default="p50")
        parser.add_argument("--operator")
        parser.add_argument("--production-status", choices=["producing", "inactive", "unknown"])
        parser.add_argument("--subsea-completion-type")
        parser.add_argument("--h2s", help="ever_yes, latest_yes, latest_no, conflict, unknown, no_response, "
                            "measured, not_measured, uncertain, measurement_conflict or undated")
        parser.add_argument("--h2s-focus", choices=get_args(H2sFocus), help="Filter wells by H₂S history evidence")
        parser.add_argument("--gas-unit", choices=["ppm", "%", "mol%"])
        parser.add_argument("--depth-source", choices=["reported", "terrain"], default="reported")
        for attr in ("min-depth-m", "max-depth-m", "min-slope-deg", "max-slope-deg"):
            parser.add_argument("--" + attr, type=float)
        parser.add_argument("--terrain", choices=TERRAIN_MODES)
        for key in ("gebco", "boem-dir", "bluetopo-dir", "horizontal-grid", "vdatum-grid"):
            parser.add_argument("--" + key, type=Path)
        parser.add_argument("--sort", choices=["api", "asc", "desc"], default="api")
        parser.add_argument("--page", type=int, default=1)
        parser.add_argument("--page-size", type=int, default=25)
        if action == "indicators":
            parser.add_argument("--bhp-metric", action="store_true",
                                help="Add screened kPa(a), °C and metric test depths. Summarize active BHP values in SI.")
            gulf_spatial.register(parser)


def _population(data_dir, args):
    from well_research_msl import check_map_coordinates
    from well_research_spatial import _selection
    from spatial.wells import SpatialWells
    from spatial.geodata import FacilityData
    from spatial.selection import filter_spatial_rows
    from spatial.terrain import horizontal_coordinates

    args.geometry = args.geometry or args.location
    check_map_coordinates(data_dir / "df_boreholes.parquet", require_bottom=True)
    pipelines = None
    if args.segment is not None:
        coordinates = horizontal_coordinates(args.horizontal_grid or data_dir / "unzipped" / "us_noaa_conus.tif")
        pipelines = FacilityData(data_dir, "Pipelines", args.pipelines_gdb, coordinates)
    selection, lines, operation = _selection(args, pipelines)
    reader = SpatialWells(data_dir)
    rows = reader._candidates(None, args.location, args.block, args.wellhead_api, args.api)
    if args.field:
        rows = [r for r in rows if r["field_code"] == args.field]
    if selection:
        rows = filter_spatial_rows(rows, selection, data_directory=data_dir, pipeline_lines=lines)
    for row in rows:
        row.pop("original_longitude")
        row.pop("original_latitude")
        row.update(depth_m=None, slope_deg=None, elevation_m=None)
        for name in ("spatial_point", "spatial_origin"):
            if name in row:
                row[name + "_longitude"], row[name + "_latitude"] = row.pop(name)
    return rows, operation


def run(args, data_dir, envelope):
    from well_research_current import ResearchDataError
    from well_research_indicators import GulfEngineeringRepository, UNITS

    engine = GulfEngineeringRepository(data_dir)
    datasets = ["boreholes"]
    warnings = []
    external = []
    reports = ()
    source_family = "Gulf well register, operations, tests, chemistry, cost and OGOR-A"
    join_identifier = "Exact API and inclusive month cutoff. Dated and undated indicators are identified separately."
    units = UNITS
    if args.action == "indicator-options":
        data = dict(engine.filter_options(), metrics=get_args(Metric), scenarios=get_args(Scenario))
    else:
        if min(args.page, args.page_size) < 1:
            raise ValueError("Page and page size must be positive")
        opts = GulfAnalysis(**{key: getattr(args, key) for key in GulfAnalysis.model_fields})
        h2s = opts.metric == "h2s_history"
        spatial = gulf_spatial.options(args, opts.metric) if args.action == "indicators" else None
        if h2s and (spatial or args.terrain or getattr(args, "bhp_metric", False)):
            raise ValueError("Grid, heatmap, terrain and BHP options require a different metric from h2s_history")
        selection_version = engine.version if h2s else None
        population, operation = _population(data_dir, args)
        if args.geometry == "trajectory":
            datasets.append("azimuth")
        if (opts.metric in {"slope_deg", "depth_m", "elevation_m"} or opts.depth_source == "terrain"
                or opts.min_slope_deg is not None or opts.max_slope_deg is not None or args.terrain):
            from spatial.terrain import terrain_for_data
            terrain = terrain_for_data(data_dir, args.gebco, args.boem_dir, args.horizontal_grid,
                                       args.vdatum_grid, args.bluetopo_dir)
            source = args.terrain or "auto"
            version = terrain.version
            samples = terrain.sample([(r["longitude"], r["latitude"]) for r in population], source)
            if version != terrain.version:
                raise ResearchDataError("Terrain inputs changed while reading")
            from well_research_spatial import _terrain_sources
            sources, missing = _terrain_sources(terrain, source)
            warnings.extend(terrain.source_warnings(source))
            warnings.extend(missing)
            external.extend((entry["id"], entry["available"]) for entry in sources)
            for row, sample in zip(population, samples, strict=True):
                row.update(sample)
        apis = [r["api"] for r in population]
        if h2s:
            metrics = engine.h2s(apis, opts.cutoff_month)
            if metrics["version"] != selection_version:
                raise ResearchDataError("H₂S sources changed during selection. Retry the selection.")
            matched, data = analyze_h2s(population, opts, metrics)
            datasets.extend(H2S_DATASETS)
            reports = ("chemistry",)
            source_family = "Gulf well register and " + H2S_SOURCE
            join_identifier = "Exact API, permit and report identifiers with an inclusive cutoff month."
        else:
            metrics = engine.metrics(apis, opts.cutoff_month, opts.scenario)
            matched, data = analyze_wells(population, opts, metrics, bhp_metric=getattr(args, "bhp_metric", False))
            datasets += ["production", "wellpath_metrics", "war_main", "war_main_prop", "war_tubular",
                         "apm_applications", "apm_questions", "apm_question_responses", "bhp", "decom_spud_well"]
            reports = ("chemistry", "workovers")
        if operation:
            data["horizontal_operation"] = operation
        if args.segment:
            external.append(("Pipelines.gdb", True))
        if args.api:
            requested = list(dict.fromkeys(args.api))
            returned = {r["api"] for r in matched}
            data["selection_coverage"] = {
                "requested": len(requested), "eligible": len(apis), "matching": len(returned),
                "not_returned": [api for api in requested if api not in returned],
            }
            if h2s:
                data["selection_coverage"]["with_history"] = data["known"]
            else:
                data["selection_coverage"]["with_estimate"] = sum(
                    r["engineering"].get("abandonment_cost_usd") is not None for r in matched
                )
        if len(matched) <= 800:
            data["selected_apis"] = [r["api"] for r in matched]
        units = data["units"]
        warnings.extend(metrics["warnings"])
        if args.sort != "api":
            known = [r for r in matched if r["metric_value"] is not None]
            known.sort(key=lambda r: r["metric_value"], reverse=args.sort == "desc")
            matched = known + [r for r in matched if r["metric_value"] is None]
        if spatial:
            spatial["metric"] = data["metric"]
            data.update(gulf_spatial.summarize(matched, unit=data["unit"], **spatial))
        if args.action == "indicator-evidence":
            apis_with_match = [r["api"] for r in matched]
            if h2s:
                evidence = engine.h2s(apis_with_match, opts.cutoff_month, detail=True)
                matched = evidence["records"]
                for record in matched:
                    record["api_well_number"] = record.pop("api")
            else:
                evidence = engine.evidence(apis_with_match, opts.cutoff_month, opts.scenario)
                matched = evidence["rows"]
            if evidence["version"] != metrics["version"]:
                raise ResearchDataError("Evidence release changed during selection")
        start = (args.page-1) * args.page_size
        data.update(total_count=len(matched), page=args.page, page_size=args.page_size,
                    rows=matched[start:start+args.page_size],
                    not_in_population=sorted(set(args.api or []) - set(apis)))
    query = {k: v for k, v in vars(args).items() if v is not None and k not in {
        "output", "data_dir", "gebco", "boem_dir", "bluetopo_dir", "pipelines_gdb", "horizontal_grid", "vdatum_grid"
    }}
    result = envelope("wells." + args.action, query, data, data_dir=data_dir, datasets=datasets,
                    source_family=source_family, join_identifier=join_identifier,
                    units=units, warnings=warnings)
    for name in reports:
        engine.add_report_coverage(result, name)
    for name, available in external:
        result["provenance"]["datasets"].append(name)
        result["coverage"].append({"source": name, "family": "spatial", "required": False,
                                   "record_count": None, "status": "available" if available else "missing"})
    return result, 0
