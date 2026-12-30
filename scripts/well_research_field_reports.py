"""Read published BOEM field reserves and compare sand injection with production."""

from __future__ import annotations

import argparse
from calendar import monthrange
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date
import json
import re

import duckdb

from well_research_config import DATASET_CATALOG
from well_research_core import ResearchDataError
from well_research_geology_data import Geology, SQL_DIR, _available, _rows, run_geology_sql, sha256_file


RESERVES_DIRECTORY = "engineering_bulk/field_reserves"
RESERVES_URL = "https://www.data.boem.gov/Main/HtmlPage.aspx?page=estimated2024"
PRODUCT_SUFFIXES = {"oil": "oil_bbl", "gas": "gas_mcf", "boe": "boe"}
ATLAS = ("df_sand_history", "df_sand_completion_history")
PRODUCTION = "df_gom_production"
POSITION_SOURCES = ("df_boreholes", "df_points")
METRICS = ("water_injection_bbl", "oil_bbl", "produced_water_bbl")
MAX_MONTHS = 240


def _field_code(value):
    code = value.strip().upper()
    if not code or len(code) > 40:
        raise argparse.ArgumentTypeError("enter an exact field code of 1 to 40 characters")
    return code


def _api(value):
    if not re.fullmatch(r"[0-9]{12}", value):
        raise argparse.ArgumentTypeError("enter an exact 12-digit API well number")
    return value


def _month(value):
    if re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value):
        try:
            return date.fromisoformat(value + "-01")
        except ValueError:
            pass
    raise argparse.ArgumentTypeError("enter a valid month in YYYY-MM format")


def register_fields(field_commands):
    reserves = field_commands.add_parser("reserves", help="BOEM annual field reserves and revisions")
    reserves.add_argument("field_code", type=_field_code)

    injection = field_commands.add_parser("injection", help="Compare dated sand injection and production")
    commands = injection.add_subparsers(dest="injection_action", required=True)
    sands = commands.add_parser("sands", help="List 2024 Atlas sands and the field's reporting dates")
    sands.add_argument("field_code", type=_field_code)
    series = commands.add_parser("series", help="Compare injection and production for one Atlas sand")
    series.add_argument("field_code", type=_field_code)
    series.add_argument("sand_id", type=int)
    series.add_argument("from_month", type=_month)
    series.add_argument("to_month", type=_month)
    series.add_argument("--version", help="Publication version from fields injection sands")
    series.add_argument("--injector", type=_api, help="Limit monthly injection to this API")
    series.add_argument("--producer", type=_api, help="Limit monthly production to this API")
    series.add_argument("--lag-months", type=int, choices=range(13), default=1, metavar="0..12")
    series.add_argument("--basis", choices=("volume", "calendar_rate"), default="volume")


def _change(current, prior):
    return current - prior if current is not None and prior is not None else None


def _reserve_product(row, prior, suffix):
    volumes = {kind: row[f"{kind}_{suffix}"] for kind in ("original", "cumulative", "remaining")}
    revision = _change(volumes["original"], prior.get(f"original_{suffix}"))
    cumulative_change = _change(volumes["cumulative"], prior.get(f"cumulative_{suffix}"))
    remaining_change = _change(volumes["remaining"], prior.get(f"remaining_{suffix}"))
    return {
        **volumes,
        "revision": revision,
        "cumulative_change": cumulative_change,
        "remaining_change": remaining_change,
        "difference": _change(remaining_change, _change(revision, cumulative_change)),
    }


def _reserve_publication(data_dir):
    directory = data_dir / RESERVES_DIRECTORY
    try:
        version = json.loads((directory / "current.json").read_text(encoding="utf-8"))["version"]
        if not isinstance(version, str) or not re.fullmatch(r"v\d+-[0-9a-f]{24}", version):
            return None
        release = directory / version
        manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
        path = release / "field_reserves.parquet"
        if (manifest["version"] == version and manifest["table"] == "field_reserves"
                and manifest["schema_version"] == 1 and manifest["rows"] > 0
                and path.stat().st_size == manifest["parquet_bytes"]
                and sha256_file(path) == manifest["parquet_sha256"]
                and isinstance(manifest["sources"][0]["missing_years"], list)):
            return path, manifest
    except (OSError, KeyError, ValueError, TypeError, IndexError):
        pass
    return None


def _reserves(data_dir, code, envelope):
    publication = _reserve_publication(data_dir)
    data = {
        "field_code": code, "publication_url": RESERVES_URL, "version": None,
        "publication_missing_years": [], "rows": [], "status": "source_unavailable",
    }
    warnings = ["The local BOEM field reserve history publication is unavailable."]
    coverage_path = f"{RESERVES_DIRECTORY}/current.json"
    record_count = None
    if publication is not None:
        path, manifest = publication
        coverage_path = path.relative_to(data_dir).as_posix()
        record_count = manifest["rows"]
        with duckdb.connect() as con:
            records = _rows(con, """
                SELECT * FROM read_parquet(?) WHERE field_code = ? ORDER BY reserve_year DESC
            """, [str(path), code])
        by_year = {row["reserve_year"]: row for row in records}
        if len(by_year) != len(records):
            raise ResearchDataError("The BOEM field reserve publication contains duplicate field years.")

        for row in records:
            prior = by_year.get(row["reserve_year"] - 1)
            data["rows"].append({
                **{key: row[key] for key in ("reserve_year", "effective_date", "discovery_year", "source_row")},
                "previous_year": prior["reserve_year"] if prior else None,
                "products": {
                    product: _reserve_product(row, prior or {}, suffix)
                    for product, suffix in PRODUCT_SUFFIXES.items()
                },
            })
        data.update(
            version=manifest["version"],
            publication_missing_years=manifest["sources"][0]["missing_years"],
            status="available" if records else "no_records",
        )
        warnings = []

    result = envelope(
        "fields.reserves", {"field_code": code}, data, data_dir=data_dir, datasets=[],
        source_family="BOEM Reserve History for Fields, HIST - 2024",
        join_identifier="Exact field code and reserve year", warnings=warnings,
        units={"oil": "bbl", "gas": "Mcf", "boe": "BOE"},
        derived_fields={
            "revision": "Current minus preceding calendar year's reported original reserves",
            "cumulative_change": "Current minus preceding calendar year's reported cumulative production",
            "difference": "Reported remaining change minus (revision minus cumulative change)",
        },
    )
    result["provenance"]["datasets"].append(coverage_path)
    result["coverage"].append({
        "source": coverage_path, "family": "reserves", "record_count": record_count,
        "status": "available" if publication else "unavailable", "required": False,
    })
    return result, 0


@contextmanager
def _injection_views(con, data_dir, files, tables):
    stamps = {}
    for table in tables:
        name = f"{table}.parquet"
        path = data_dir / name
        if name not in files or path.resolve().parent != data_dir.resolve():
            raise ResearchDataError(f"Unpublished field injection input: {name}")
        stamps[path] = path.stat()
        expected = files[name]
        if stamps[path].st_size != expected["bytes"] or (
            expected.get("sha256") and sha256_file(path) != expected["sha256"]
        ):
            raise ResearchDataError(f"Field injection input differs from publication: {name}")
        con.read_parquet(str(path), file_row_number=table == PRODUCTION).create_view("src_" + table)
    yield
    for path, before in stamps.items():
        after = path.stat()
        if (before.st_ino, before.st_mtime_ns, before.st_size) != (after.st_ino, after.st_mtime_ns, after.st_size):
            raise ResearchDataError("Field injection inputs changed during this query. Reload the sand and retry.")


def _sands(con, field):
    sands = _rows(con, """
        WITH links AS (
            SELECT field, play_number, sand, count(DISTINCT api_well_number) AS linked_wells,
                   list(DISTINCT reservoir_name ORDER BY reservoir_name)
                       FILTER (WHERE nullif(trim(reservoir_name), '') IS NOT NULL) AS reservoirs
            FROM src_df_sand_completion_history
            WHERE edition = 2024 AND field = ? AND completion_date IS NOT NULL
            GROUP BY ALL
        )
        SELECT s.sand_id, s.sand, s.play_name, s.play_number,
               coalesce(l.linked_wells, 0) AS linked_wells, coalesce(l.reservoirs, []) AS reservoirs
        FROM src_df_sand_history s LEFT JOIN links l USING (field, play_number, sand)
        WHERE s.edition = 2024 AND s.field = ?
        ORDER BY linked_wells DESC, s.sand, s.sand_id
    """, [field, field])
    first, last = None, None
    if sands:
        first, last = con.execute("""
            SELECT strftime(min("Production Date"), '%Y-%m'), strftime(max("Production Date"), '%Y-%m')
            FROM src_df_gom_production WHERE "Field Name Code" = ?
        """, [field]).fetchone()
    return {"sands": sands, "first_month": first, "last_month": last}


def _series(con, field, sand_id, start, end):
    if not con.execute("""
        SELECT 1 FROM src_df_sand_history WHERE edition = 2024 AND field = ? AND sand_id = ?
    """, [field, sand_id]).fetchone():
        raise ResearchDataError(f"2024 Atlas sand {sand_id} was not found in field {field}.")
    for name, value in (("field_code", field), ("sand_id", sand_id), ("from_month", start), ("to_month", end)):
        con.execute(f"SET VARIABLE {name} = ?", [value])
    con.execute("""
        CREATE TEMP TABLE sand_apis AS
        SELECT DISTINCT x.api_well_number AS api
        FROM src_df_sand_completion_history x
        JOIN src_df_sand_history s USING (edition, field, sand, play_number)
        WHERE s.edition = 2024 AND s.field = getvariable('field_code')
          AND s.sand_id = getvariable('sand_id') AND x.api_well_number IS NOT NULL;
        CREATE TEMP VIEW df_sand_history AS
        FROM src_df_sand_history WHERE edition = 2024;
        CREATE TEMP VIEW df_sand_completion_history AS
        FROM src_df_sand_completion_history
        WHERE edition = 2024 AND api_well_number IN (SELECT api FROM sand_apis);
        CREATE TEMP VIEW df_api_well_completions AS
        FROM src_df_api_well_completions WHERE api_well_number IN (SELECT api FROM sand_apis);
        CREATE TEMP VIEW df_gom_production AS FROM src_df_gom_production;
    """)
    run_geology_sql(con, "sand_links")
    run_geology_sql(con, "atlas_periods")
    reports = _rows(con, (SQL_DIR / "field_injection.sql").read_text(encoding="utf-8"))
    wells = _rows(con, """
        WITH links AS (
            SELECT a.api_well_number AS api, a.source_row, a.well_name,
                   struct_pack(
                       source_row := a.source_row, lease := a.lease, pic := a.interval_code,
                       start_date := a.completion_date::DATE, reservoir := a.reservoir_name,
                       link_status := a.link_status
                   ) AS evidence
            FROM atlas_link a JOIN df_sand_history h USING (edition, field, sand, play_number)
            WHERE h.sand_id = getvariable('sand_id')
        )
        SELECT api, list(DISTINCT well_name ORDER BY well_name)
                        FILTER (WHERE well_name IS NOT NULL) AS well_names,
               list(evidence ORDER BY source_row) AS atlas_links
        FROM links GROUP BY api ORDER BY api
    """)
    return reports, wells


def _valid_position(lon, lat):
    return lon is not None and lat is not None and -180 <= lon < 0 and 0 < lat <= 90


def _bottomholes(con, apis, position_sources):
    if "df_boreholes" not in position_sources:
        return {}
    headers = _rows(con, """
        SELECT api_well_number AS api, min(bh_total_md) AS total_md_ft,
               min(botm_latitude_wgs84) AS lat, min(botm_longitude_wgs84) AS lon
        FROM src_df_boreholes WHERE api_well_number IN (SELECT unnest(?))
        GROUP BY api_well_number
        HAVING count(DISTINCT (bh_total_md, botm_latitude_wgs84, botm_longitude_wgs84)) = 1
    """, [apis])
    positions = {
        row["api"]: (row["lon"], row["lat"], "filed_bottomhole")
        for row in headers if _valid_position(row["lon"], row["lat"])
    }
    if "df_points" in position_sources:
        from well_research_msl import END_MD_LIMIT_FT

        surveys = _rows(con, """
            WITH last_station AS (
                SELECT "API Number" AS api, "Survey Point MD" AS md_ft,
                       "Latitude_WGS84" AS lat, "Longitude_WGS84" AS lon
                FROM src_df_points WHERE "API Number" IN (SELECT unnest(?))
                QUALIFY md_ft = max(md_ft) OVER (PARTITION BY api)
            )
            SELECT api, min(md_ft) AS md_ft, min(lat) AS lat, min(lon) AS lon
            FROM last_station GROUP BY api
            HAVING count(DISTINCT (lat, lon)) = 1
        """, [apis])
        depths = {row["api"]: row["total_md_ft"] for row in headers}
        for row in surveys:
            depth = depths.get(row["api"])
            if (depth is not None and depth > 0 and row["md_ft"] is not None
                    and abs(depth - row["md_ft"]) <= END_MD_LIMIT_FT
                    and _valid_position(row["lon"], row["lat"])):
                positions[row["api"]] = (row["lon"], row["lat"], "surveyed_bottomhole")
    return positions


def _distances(con, reports, position_sources):
    injectors = {row["api"] for row in reports if row["assignment"] == "matched" and row["activity"] == "injection"}
    producers = {row["api"] for row in reports if row["assignment"] == "matched" and row["activity"] == "production"}
    if not injectors or not producers:
        return []
    positions = _bottomholes(con, sorted(injectors | producers), position_sources)
    geod = None
    if len(positions) > 1:
        from pyproj import Geod

        geod = Geod(ellps="WGS84")
    distances = []
    for injector in sorted(injectors):
        for producer in sorted(producers - {injector}):
            a, b = positions.get(injector), positions.get(producer)
            distances.append({
                "injector_api": injector, "producer_api": producer,
                "injector_position": a[2] if a else None, "producer_position": b[2] if b else None,
                "distance_m": geod.inv(*a[:2], *b[:2])[2] if geod and a and b else None,
            })
    return distances


def _report_selected(report, injector, producer):
    if report["activity"] == "injection":
        return not injector or report["api"] == injector
    if report["activity"] == "production":
        return not producer or report["api"] == producer
    return not (injector or producer) or report["api"] in (injector, producer)


def _total(reports, metric):
    values = [row[metric] for row in reports]
    return sum(values) if values and None not in values else None


def _completion_keys(reports):
    return Counter(
        (row["api"], row["lease"], row["pic"], row["product_code"], row["completion_periods"][0]["record_ids"])
        for row in reports
    )


def _month_index(value):
    return 12 * value.year + value.month - 1


def _monthly(reports, args):
    by_month = defaultdict(list)
    for report in reports:
        if _report_selected(report, args.injector, args.producer):
            by_month[report["month"]].append(report)
    monthly, injection_keys, production_keys = [], [], []
    for index in range(_month_index(args.from_month), _month_index(args.to_month) + 1):
        year, month = divmod(index, 12)
        first_day = date(year, month + 1, 1)
        selected = by_month[first_day]
        injection = [row for row in selected if row["assignment"] == "matched" and row["activity"] == "injection"]
        production = [row for row in selected if row["assignment"] == "matched" and row["activity"] == "production"]
        included_count = len(injection) + len(production)
        calendar_days = monthrange(first_day.year, first_day.month)[1]
        volumes = {key: _total(rows, key) for rows, key in zip((injection, production, production), METRICS)}
        monthly.append({
            "month": first_day.isoformat()[:7],
            "calendar_days": calendar_days,
            "injector_count": len({row["api"] for row in injection}),
            "producer_count": len({row["api"] for row in production}),
            "included_count": included_count, "excluded_count": len(selected) - included_count,
            **volumes,
            "calendar_rates_bbl_day": {
                key: value / calendar_days if value is not None else None for key, value in volumes.items()
            },
        })
        injection_keys.append(_completion_keys(injection))
        production_keys.append(_completion_keys(production))
    return monthly, injection_keys, production_keys


def _lagged_changes(monthly, injection_keys, production_keys, lag, basis):
    rows = monthly if basis == "volume" else [row["calendar_rates_bbl_day"] for row in monthly]
    changes = []
    for index in range(1, len(rows) - lag):
        response = index + lag
        if injection_keys[index - 1] != injection_keys[index] or production_keys[response - 1] != production_keys[response]:
            continue
        injection = _change(rows[index][METRICS[0]], rows[index - 1][METRICS[0]])
        oil = _change(rows[response][METRICS[1]], rows[response - 1][METRICS[1]])
        water = _change(rows[response][METRICS[2]], rows[response - 1][METRICS[2]])
        if injection is not None and (oil is not None or water is not None):
            changes.append({
                "injection_month": monthly[index]["month"], "production_month": monthly[response]["month"],
                "injection": injection, "oil": oil, "water": water,
            })
    return changes


def _injection(args, data_dir, envelope):
    query = {"field_code": args.field_code}
    tables = (*ATLAS, PRODUCTION)
    series = args.injection_action == "series"
    if series:
        if args.sand_id <= 0:
            raise ValueError("Use a positive sand ID from fields injection sands.")
        if not 0 <= _month_index(args.to_month) - _month_index(args.from_month) < MAX_MONTHS:
            raise ValueError(f"Select 1 to {MAX_MONTHS} months in chronological order.")
        if args.version and not re.fullmatch(r"[0-9a-f]{64}", args.version):
            raise ValueError("Use the 64-character publication version from fields injection sands.")
        query.update(
            sand_id=args.sand_id, from_month=args.from_month.isoformat()[:7], to_month=args.to_month.isoformat()[:7],
            version=args.version, injector=args.injector, producer=args.producer, lag_months=args.lag_months,
            basis=args.basis,
        )
        tables += ("df_api_well_completions",)

    with Geology(data_dir)._publication(("atlas_2024",)) as (con, data, files):
        data["field_code"] = args.field_code
        if series:
            if args.version and args.version != data["version"]:
                raise ValueError("Data publication changed. Reload fields injection sands and choose the sand again.")
            data.update(sand_id=query["sand_id"], from_month=query["from_month"], to_month=query["to_month"],
                        reports=[], wells=[], distances=[], monthly=[], lagged_changes=[])
        else:
            data.update(sands=[], first_month=None, last_month=None)
        atlas_available = _available(data, "atlas_2024")
        positions = ()
        if atlas_available:
            if series and "df_boreholes.parquet" in files:
                positions = tuple(source for source in POSITION_SOURCES if f"{source}.parquet" in files)
            with _injection_views(con, data_dir, files, (*tables, *positions)):
                if series:
                    reports, data["wells"] = _series(con, args.field_code, args.sand_id, args.from_month, args.to_month)
                    data["reports"] = reports
                    data["distances"] = _distances(con, reports, positions)
                    monthly, injection_keys, production_keys = _monthly(reports, args)
                    data["monthly"] = monthly
                    data["lagged_changes"] = _lagged_changes(
                        monthly, injection_keys, production_keys, args.lag_months, args.basis,
                    )
                else:
                    data.update(_sands(con, args.field_code))

    warnings = [
        source["warning"] or "The 2024 BOEM Sands Atlas is unavailable in this publication."
        for source in data["sources"] if source["warning"] or source["status"] == "unavailable"
    ]
    result = envelope(
        f"fields.injection.{args.injection_action}", query, data, data_dir=data_dir, datasets=[],
        source_family="2024 BOEM Sands Atlas, BSEE API Well Completions and OGOR-A",
        join_identifier="Exact 12-digit API, lease, production interval code and completion dates",
        warnings=warnings,
        units={"water_injection_bbl": "surface bbl", "oil_bbl": "surface bbl", "produced_water_bbl": "surface bbl",
               "reported_gas_mcf": "surface Mcf", "distance_m": "m", "calendar_rates_bbl_day": "surface bbl/day",
               "lagged_changes": "surface bbl" if query.get("basis") != "calendar_rate" else "surface bbl/day"},
        derived_fields={
            "rate_denominator_days": "Reported whole days within the assigned completion and month",
            "distance_m": "Horizontal WGS84 distance between surveyed or filed bottomhole positions",
            "calendar_rates_bbl_day": "Known matched monthly volumes divided by calendar days",
            "lagged_changes": "Month-to-month changes for stable reporting completions separated by the selected lag",
        },
    )
    # The release determines which files were eligible, even if older copies remain on disk.
    inputs = tables if atlas_available else ATLAS
    if series and atlas_available:
        inputs += POSITION_SOURCES
    for spec in DATASET_CATALOG.values():
        filename = spec["filename"]
        table = filename.removesuffix(".parquet")
        if table not in inputs:
            continue
        optional = table in POSITION_SOURCES
        used = atlas_available and (not optional or table in positions)
        if used:
            result["provenance"]["datasets"].append(filename)
        result["coverage"].append({
            "source": filename, "family": spec["family"], "required": not optional,
            "status": "available" if used else "unavailable",
            "record_count": files[filename].get("rows") if used else None,
        })
    return result, 0


def run_fields(args, data_dir, envelope):
    try:
        if args.action == "reserves":
            return _reserves(data_dir, args.field_code, envelope)
        return _injection(args, data_dir, envelope)
    except (duckdb.Error, OSError, KeyError, TypeError) as error:
        raise ResearchDataError(f"Could not read local field {args.action} evidence: {error}") from error
