"""Command-line access to numerical Gulf spatial queries."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import numpy as np

from well_research_current import ResearchDataError
from well_research_msl import survey_version


TERRAIN_MODES = ("auto", "boem", "gebco", "bluetopo", "bluetopo_auto")


def _api(value):
    if not re.fullmatch(r"[0-9]{12}", value):
        raise argparse.ArgumentTypeError("Expected a 12-digit API well number.")
    return value


def _points(parser):
    parser.add_argument("--point", dest="points", action="append", type=float, nargs=2,
                        metavar=("LON", "LAT"), help="Repeat for each WGS84 vertex.")


def _bounds(parser, *, required=False):
    parser.add_argument("--bounds", type=float, nargs=4, required=required,
                        metavar=("WEST", "SOUTH", "EAST", "NORTH"))


def _assets(parser, *, platforms=False):
    parser.add_argument("--pipelines-gdb", type=Path)
    if platforms:
        parser.add_argument("--platforms-gdb", type=Path)


def _terrain(parser):
    parser.add_argument("--source", choices=TERRAIN_MODES, default="auto")
    parser.add_argument("--gebco", type=Path)
    parser.add_argument("--boem-dir", type=Path)
    parser.add_argument("--bluetopo-dir", type=Path)
    parser.add_argument("--vdatum-grid", type=Path)


def register(commands):
    spatial = commands.add_parser("spatial", help="Distances, spatial well and facility searches, and seabed measurements")
    actions = spatial.add_subparsers(dest="action", required=True)

    distance = actions.add_parser("distance", help="Measure WGS84 ellipsoidal distance along a path")
    _points(distance)
    distance.add_argument("--segment", type=int)
    _assets(distance)

    nearest = actions.add_parser("nearest", help="Find closest eligible platform and pipeline")
    nearest.add_argument("longitude", type=float)
    nearest.add_argument("latitude", type=float)
    nearest.add_argument("--scope", choices=("active", "all"), default="active")
    nearest.add_argument("--platform-scope", choices=("active", "all"))
    nearest.add_argument("--pipeline-status")
    nearest.add_argument("--pipeline-product", action="append", default=[])
    nearest.add_argument("--pipeline-company")
    _assets(nearest, platforms=True)

    wells = actions.add_parser("wells", help="Select Gulf wells by rectangle, polygon, radius, or corridor")
    _bounds(wells)
    _points(wells)
    wells.add_argument("--center", type=float, nargs=2, metavar=("LON", "LAT"))
    wells.add_argument("--radius-m", type=float)
    wells.add_argument("--corridor-m", type=float)
    wells.add_argument("--segment", type=int)
    wells.add_argument("--geometry", choices=("surface", "bottom", "trajectory"), default="surface")
    wells.add_argument("--scope", choices=("surface", "bottom", "field", "surface_area", "bottom_area"),
                       default="surface", help="Interpretation of --code.")
    wells.add_argument("--code")
    wells.add_argument("--api", type=_api, action="append", dest="apis")
    wells.add_argument("--wellhead-api", type=_api, help="Select the API and all APIs sharing its reported wellhead.")
    _assets(wells)

    tracks = actions.add_parser("tracks", help="Read ordered directional-survey stations and nominal MSL evidence")
    tracks.add_argument("apis", nargs="+", type=_api)
    tracks.add_argument("--original", action="store_true")

    metadata = actions.add_parser("terrain", help="Report local seabed sources and their availability")
    point = actions.add_parser("point", help="Sample seabed elevation, depth and slope at one location")
    point.add_argument("longitude", type=float)
    point.add_argument("latitude", type=float)

    profile = actions.add_parser("profile", help="Sample seabed along a polyline or original pipeline parts")
    _points(profile)
    profile.add_argument("--segment", type=int)
    profile.add_argument("--spacing-m", type=float, default=500)
    _assets(profile)

    section = actions.add_parser("section", help="Calculate a WGS84 A–B engineering section")
    _points(section)
    section.add_argument("--width-m", type=float, default=500, help="Distance on each side of A–B.")
    section.add_argument("--spacing-m", type=float, default=100)
    _assets(section, platforms=True)

    grid = actions.add_parser("grid", help="Read a rectangular sample of numeric elevations")
    _bounds(grid, required=True)
    grid.add_argument("--size", type=int, default=97)

    crossing = actions.add_parser("track-seabed", help="Find numerical seabed crossings of a directional survey")
    crossing.add_argument("api", type=_api)
    crossing.add_argument("--strict", action="store_true", help="Require a strict end-depth match for the MSL overlay.")
    _bounds(crossing, required=True)
    crossing.add_argument("--projection-bounds", type=float, nargs=4, metavar=("WEST", "SOUTH", "EAST", "NORTH"),
                          help="Use the desktop scene bounds for an exact tangent plane origin.")
    for parser in (distance, nearest, wells, metadata, point, profile, section, grid, crossing):
        parser.add_argument("--horizontal-grid", type=Path, help="Verified NOAA NADCON us_noaa_conus.tif.")
    for parser in (wells, metadata, point, profile, section, grid, crossing):
        _terrain(parser)


def _position(point):
    lon, lat = point
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError("Expected longitude, latitude in WGS84 degrees.")
    return lon, lat


def _path(points, minimum=2, maximum=1000):
    if not points or not minimum <= len(points) <= maximum:
        raise ValueError(f"Provide {minimum} to {maximum} WGS84 vertices." if minimum != maximum
                         else f"Provide exactly {minimum} WGS84 vertices.")
    return [_position(point) for point in points]


def _range(value, minimum, maximum, label):
    if not minimum <= value <= maximum:
        raise ValueError(f"{label} must be between {minimum:g} and {maximum:g}.")
    return value


def _api_list(values):
    from spatial.wells import MAX_WELL_DETAILS

    apis = list(dict.fromkeys(values))
    if len(apis) > MAX_WELL_DETAILS:
        raise ValueError(f"Request at most {MAX_WELL_DETAILS} API well numbers.")
    return apis


def _lines(args, pipelines):
    if (args.points is None) == (args.segment is None):
        raise ValueError("Specify repeated --point LON LAT or --segment NUMBER.")
    if args.points:
        return [_path(args.points)], "EPSG:4326"
    number = _range(args.segment, 1, 2_147_483_647, "Segment number")
    try:
        return pipelines.profile_lines(number)
    except LookupError as error:
        raise ResearchDataError(str(error)) from error


def _selection(args, pipelines):
    from spatial.selection import BufferSelection, PolygonSelection, RadiusSelection, RectangleSelection

    if sum(value is not None for value in (args.bounds, args.center, args.points, args.segment)) > 1:
        raise ValueError("Choose one spatial selection.")
    if args.radius_m is not None and args.center is None:
        raise ValueError("--radius-m requires --center.")
    if args.corridor_m is not None and (args.points is None and args.segment is None):
        raise ValueError("--corridor-m requires a line or pipeline segment.")
    kind = {"geometry": args.geometry}
    if args.bounds is not None:
        return RectangleSelection(bounds=args.bounds, **kind), None, None
    if args.center is not None:
        radius = 5000 if args.radius_m is None else args.radius_m
        return RadiusSelection(center=args.center, radius_m=radius, **kind), None, None
    if args.segment is not None or args.corridor_m is not None:
        width = 500 if args.corridor_m is None else args.corridor_m
        selected = BufferSelection(distance_m=width, segment_number=args.segment, points=args.points, **kind)
        lines, operation = _lines(args, pipelines) if args.segment is not None else (None, "EPSG:4326")
        return selected, lines, operation
    if args.points:
        return PolygonSelection(points=args.points, **kind), None, None
    return None, None, None


def _terrain_sources(terrain, source):
    from spatial.terrain import _SELECTIONS

    sources = terrain.sources()
    expected = set(_SELECTIONS[source])
    if source.startswith("bluetopo"):
        expected.add("bluetopo")
    relevant = [item for item in sources if item["id"] in expected]
    warnings = [f"Local terrain source {item['id']} is unavailable." for item in relevant
                if not item["available"] and not item["warning"]]
    if "bluetopo" in expected and not any(item["id"] == "bluetopo" for item in relevant):
        relevant.append({"id": "bluetopo", "available": False})
    return relevant, warnings


def _read_grid(terrain, args):
    from spatial.crossings import SOURCE_IDS, grid_values

    size = _range(args.size, 9, 201, "Grid size")
    lon, lat, (native, codes), msl, model, unconverted = grid_values(terrain, args.bounds, size, args.source)
    samples = []
    for index, (x, y, height, code) in enumerate(zip(lon.flat, lat.flat, native.flat, codes.flat, strict=True)):
        sample = {"longitude": x, "latitude": y, "elevation_m": height, "source_code": code}
        if msl is not None:
            sample.update(msl_elevation_m=msl[0].flat[index], msl_source_code=msl[1].flat[index])
        samples.append(sample)
    return {"size": size, "samples": samples, "source_codes": dict(enumerate(SOURCE_IDS)),
            "valid_sample_count": int(np.isfinite(native).sum()),
            "msl_valid_sample_count": int(np.isfinite(msl[0]).sum()) if msl is not None else None,
            "vdatum_model": model, "unconverted": unconverted}


def _track_crossings(wells, terrain, args):
    from spatial.crossings import TangentPlane, grid_values, survey_seabed, terrain_triangles

    tracks = wells.tracks([args.api])
    lon, lat, native, msl, model, unconverted = grid_values(terrain, args.bounds, 97, args.source)
    if args.projection_bounds is not None:
        west, south, east, north = args.projection_bounds
        if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
            raise ValueError("Expected a nonempty WGS84 projection extent.")
    plane = TangentPlane(args.projection_bounds or args.bounds)
    values = msl if msl is not None else native
    triangles, sources = terrain_triangles(plane, lon, lat, *values)
    track = tracks["tracks"][0] if tracks["tracks"] else {}
    excluded = args.strict and track.get("msl_display_level") == "estimated"
    seabed = (survey_seabed(track, plane, triangles, sources)
              if track and not excluded else {"crossings": [], "intervals": []})
    crossings = seabed["crossings"]
    warnings = []
    if not track or track["msl_rkb_ft"] is None:
        warnings.append("The selected survey has no supported nominal MSL datum.")
    if excluded:
        warnings.append("Strict end-depth screening excludes this estimated MSL reference.")
    if not len(triangles):
        warnings.append("No compatible terrain faces in the requested extent.")
    return {
        "api": args.api, "survey_version": tracks["survey_version"], "vertical_reference": "MSL",
        "excluded_by_strict_filter": excluded,
        "msl_status": track.get("msl_status"), "msl_display_level": track.get("msl_display_level"),
        "msl_rkb_ft": track.get("msl_rkb_ft"), "station_count": len(track.get("stations", ())),
        "grid_size": 97, "terrain_face_count": len(triangles),
        "crossing": crossings[0] if crossings else None, **seabed,
        "vdatum_model": model, "unconverted": unconverted, "warnings": warnings,
    }


def _station_rows(track, original):
    fields = ["longitude", "latitude", "md_ft", "tvd_ft"]
    if original:
        fields.extend(("reported_longitude", "reported_latitude", "deviation_deg", "azimuth_deg"))
    return {**track, "stations": [dict(zip(fields, station, strict=True)) for station in track["stations"]]}


def run(args, data_dir, envelope):
    from spatial.facilities import nearest_facilities
    from spatial.geodata import FacilityData
    from spatial.profile import _measure, seabed_profile, summarize_profile
    from spatial.section import MAX_WIDTH_M, engineering_section
    from spatial.terrain import terrain_for_data
    from spatial.wells import SpatialWells

    action = args.action
    query = {key: value for key, value in vars(args).items() if key in {
        "points", "longitude", "latitude", "source", "scope", "platform_scope", "pipeline_status",
        "pipeline_product", "pipeline_company", "bounds", "center", "radius_m", "geometry", "code",
        "apis", "wellhead_api", "corridor_m", "segment", "original", "spacing_m", "width_m", "size",
        "api", "projection_bounds", "strict",
    } and value is not None}
    terrain = None
    pipelines = platforms = None
    if action != "tracks":
        terrain = terrain_for_data(
            data_dir, gebco=getattr(args, "gebco", None), boem_dir=getattr(args, "boem_dir", None),
            horizontal_grid=args.horizontal_grid, vdatum_grid=getattr(args, "vdatum_grid", None),
            bluetopo_dir=getattr(args, "bluetopo_dir", None),
        )
        if hasattr(args, "pipelines_gdb"):
            pipelines = FacilityData(data_dir, "Pipelines", args.pipelines_gdb, terrain.coordinates)
        if hasattr(args, "platforms_gdb"):
            platforms = FacilityData(data_dir, "Platforms", args.platforms_gdb, terrain.coordinates)
    wells = SpatialWells(data_dir)
    datasets = []
    external = []
    needs_terrain = action in {"terrain", "point", "wells", "profile", "section", "grid", "track-seabed"}
    terrain_version = terrain.version if needs_terrain else None
    if action == "distance":
        lines, operation = _lines(args, pipelines)
        lengths = [_measure(line)[0][-1] for line in lines]
        if not any(lengths):
            raise ValueError("Choose at least two distinct points.")
        data = {"distance_m": sum(lengths), "part_lengths_m": lengths, "horizontal_operation": operation}
    elif action == "nearest":
        data = nearest_facilities(
            pipelines, platforms, _position((args.longitude, args.latitude)), scope=args.scope,
            platform_scope=args.platform_scope,
            pipeline_status=args.pipeline_status.strip() if args.pipeline_status else None,
            pipeline_products=[product.strip() for product in args.pipeline_product],
            pipeline_company=args.pipeline_company.strip() if args.pipeline_company else None,
        )
        origin = data.pop("origin")
        data.update(origin_longitude=origin[0], origin_latitude=origin[1])
        for row in data["pipelines"] + data["platforms"]:
            row["longitude"], row["latitude"] = row.pop("point")
        datasets.append("structures")
    elif action == "terrain":
        sources = terrain.sources()
        data = {"sources": sources, "survey_version": survey_version(data_dir),
                "warnings": [entry["warning"] for entry in sources if entry["warning"]],
                "sampling": "native_cell", "unit": "m"}
    elif action == "point":
        data = {"sample": terrain.sample([_position((args.longitude, args.latitude))], args.source)[0]}
    elif action == "profile":
        lines, operation = _lines(args, pipelines)
        spacing = _range(args.spacing_m, 1, 100_000, "Sample spacing")
        data = seabed_profile(terrain, lines, spacing, args.source, include_vertices=args.points is not None)
        data.update(segment_number=args.segment, horizontal_operation=operation,
                    summary=summarize_profile(data["samples"]))
    elif action == "wells":
        selection, lines, operation = _selection(args, pipelines)
        data = wells.wells(
            terrain, spatial=selection, pipeline_lines=lines, source=args.source, scope=args.scope,
            code=args.code.strip().upper() if args.code else None, api=args.wellhead_api,
            apis=_api_list(args.apis) if args.apis else None,
        )
        if operation:
            data["corridor"] = {"distance_m": selection.distance_m,
                                "segment_number": args.segment, "horizontal_operation": operation}
        datasets.extend(("boreholes", "azimuth", "points"))
    elif action == "tracks":
        data = wells.tracks(_api_list(args.apis), include_original=args.original)
        data["tracks"] = [_station_rows(track, args.original) for track in data["tracks"]]
        datasets.extend(("boreholes", "azimuth", "points"))
    elif action == "section":
        data = engineering_section(
            terrain, wells, wells, pipelines, platforms, points=_path(args.points, 2, 2),
            width_m=_range(args.width_m, 1, MAX_WIDTH_M, "Section half-width"),
            spacing_m=_range(args.spacing_m, 1, 100_000, "Sample spacing"), source=args.source,
        )
        data["profile"]["summary"] = summarize_profile(data["profile"]["samples"])
        data["profile"]["section_summary"] = summarize_profile(
            data["profile"]["samples"], elevation_field="section_elevation_m",
        )
        datasets.extend(("boreholes", "azimuth", "points", "war_main", "war_tubular", "war_tubular_prop", "structures"))
    elif action == "grid":
        data = _read_grid(terrain, args)
    elif action == "track-seabed":
        data = _track_crossings(wells, terrain, args)
        datasets.extend(("boreholes", "azimuth", "points"))
    else:
        raise ValueError(f"Unknown spatial action {action!r}.")

    warnings = data.pop("warnings", [])
    if needs_terrain:
        if terrain.version != terrain_version:
            raise ResearchDataError("Terrain inputs changed. Retry the query.")
        sources, availability_warnings = _terrain_sources(terrain, args.source)
        warnings.extend(terrain.source_warnings(args.source))
        warnings.extend(availability_warnings)
        data["version"] = terrain_version
        if action == "terrain":
            sources = data["sources"]
        external.extend((
            entry.get("provenance", {}).get("raster")
            or (terrain.gebco_path.name if entry["id"] == "gebco" else entry["id"]),
            entry["available"],
        ) for entry in sources)
        if action == "point":
            sample = data["sample"]
            source_id = sample["source"]
            if source_id is None:
                warnings.append("No local terrain sample covers the supplied point.")
            elif source_id in {"boem_east", "boem_west", "gebco"}:
                entry = next(item for item in sources if item["id"] == source_id)
                sample.update(vertical_datum=entry["vertical_datum"], vertical_datum_basis=entry["vertical_datum_basis"])
    if action in {"nearest", "section"} or getattr(args, "segment", None) is not None:
        external.append((pipelines.path.name, pipelines.path.is_dir()))
    if action in {"nearest", "section"}:
        external.append((platforms.path.name, platforms.path.is_dir()))
    if action in {"section", "track-seabed"}:
        warnings.append("Terrain and well elevations are screening estimates.")
    if action in {"grid", "track-seabed"} and data["unconverted"]:
        warnings.append(f"VDatum coverage is missing for {data['unconverted']} BlueTopo grid samples.")
    if action == "grid" and not data["valid_sample_count"]:
        warnings.append("No local terrain samples cover the supplied grid.")
    if action == "profile" and not data["summary"]["valid_sample_count"]:
        warnings.append("No local terrain samples cover the supplied profile.")
    if action == "section":
        if not data["profile"]["section_summary"]["valid_sample_count"]:
            warnings.append("No MSL-compatible terrain samples cover the section.")
        warnings.append("A pipeline crossing gives horizontal position and chainage only. Pipeline elevation and clearance are unknown.")
    if action == "track-seabed" and data["crossing"] is None and not data["excluded_by_strict_filter"]:
        warnings.append("A null crossing may reflect missing survey or terrain coverage within the requested extent.")

    result = envelope(
        f"spatial.{action}", query, data, data_dir=data_dir, datasets=datasets,
        source_family="Local Gulf spatial sources", join_identifier="WGS84 positions; API well and facility IDs where applicable",
        warnings=warnings, units={"longitude": "deg", "latitude": "deg", "distance_m": "m", "elevation_m": "m",
                                 "md_ft": "ft", "tvd_ft": "ft", "slope_deg": "deg", "grade_deg": "deg"},
    )
    result["provenance"]["datasets"].extend(name for name, _ in external)
    result["coverage"].extend({"source": name, "family": "spatial", "record_count": None,
                               "status": "available" if available else "missing", "required": False}
                              for name, available in external)
    return result, 0
