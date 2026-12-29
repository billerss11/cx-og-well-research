"""Dated Gulf events and monthly production over unambiguous WGS84 wellheads."""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_left, bisect_right
from calendar import monthrange
from datetime import date
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Literal, get_args

import duckdb

import well_research_gulf_spatial as gulf_spatial
from well_research_sources import Sources
from well_research_current import ResearchDataError
from well_research_msl import check_map_coordinates
from well_research_production_queries import MONTHLY_VOLUME_SUMS

Bounds = tuple[float, float, float, float]
CANONICAL_API_WELL_NUMBER_PATTERN = r"^[0-9]{12}$"
HistoryTopic = Literal["drilling", "production", "platforms", "subsea", "temporary", "permanent"]
HISTORY_BATCH_LIMIT = 12

_BOREHOLES = "df_boreholes.parquet"
_PRODUCTION = "df_gom_production.parquet"
_EOR = "df_eor_mv_eor_mainquery.parquet"
_VOLUMES = tuple(gulf_spatial.PRODUCTS)
_EOR_TOPICS = ("subsea", "temporary", "permanent")
_WORLD: Bounds = (-180, -90, 180, 90)
_SOURCES = {
    "drilling": (
        "BSEE Borehole register",
        "Spud dates come from WELL_SPUD_DATE. Location uses the recorded wellhead.",
    ),
    "production": (
        "BSEE OGOR-A and Borehole register",
        "Volumes sum known well-month reports matched to mapped wellheads by API number. "
        "A blank value means no known volume for that product. Annual values sum available months.",
    ),
    "platforms": (
        "BSEE Platforms GIS and structure register",
        "Installation and removal use the published INSTALL_DATE and REMOVAL_DATE at the mapped structure.",
    ),
    "subsea": (
        "BSEE End of Operations Reports",
        "Completion reports must include an effective completed status date and confirm a subsea completion. "
        "The effective status date can differ from the equipment installation date. "
        "The analysis omits wells with only an undated subsea designation.",
    ),
    "temporary": (
        "BSEE End of Operations Reports and Borehole register",
        "Temporary abandonment uses the reported status effective date (BOREHOLE_STAT_DT). "
        "A point marks a dated change. The records may omit later changes.",
    ),
    "permanent": (
        "BSEE End of Operations Reports and Borehole register",
        "Permanent abandonment uses the reported status effective date (BOREHOLE_STAT_DT). "
        "A point marks a dated change.",
    ),
}

# Reduce the map to one unambiguous surface location per API before joining any
# event or reporting table. Independent wellbores at one location keep their IDs.
_WELL_LOCATIONS = """
    SELECT API_WELL_NUMBER AS id, coalesce(min(nullif(trim(WELL_NAME), '')), id) AS label,
        min(SURF_LONGITUDE_WGS84) AS longitude, min(SURF_LATITUDE_WGS84) AS latitude
    FROM boreholes
    WHERE REGION_CODE = 'G' AND regexp_full_match(API_WELL_NUMBER, ?)
        AND SURF_LONGITUDE_WGS84 BETWEEN -180 AND 180
        AND SURF_LATITUDE_WGS84 BETWEEN -90 AND 90
    GROUP BY id
    HAVING count(DISTINCT (SURF_LONGITUDE_WGS84, SURF_LATITUDE_WGS84)) = 1
"""

_IN_BOUNDS = "longitude BETWEEN ? AND ? AND latitude BETWEEN ? AND ?"
_PRODUCTION_FRAME = f"""
    WITH wells AS ({_WELL_LOCATIONS}),
    selected AS (SELECT * FROM wells WHERE {_IN_BOUNDS}),
    monthly AS (
        SELECT w.id, date_trunc('month', p."Production Date")::DATE AS month,
            {MONTHLY_VOLUME_SUMS}
        FROM production p JOIN selected w ON w.id = trim(p."Api Well Number")
        WHERE p."Production Date"::DATE BETWEEN ? AND ?
        GROUP BY w.id, month
    ), totals AS (
        SELECT id, {{bucket}} AS bucket, sum(oil_bbl) AS oil_bbl, sum(gas_mcf) AS gas_mcf,
            sum(water_bbl) AS water_bbl,
            count(*) AS reporting_months, strftime(max(month), '%Y-%m') AS last_reported_month,
            {{reported_periods}} AS reported_periods
        FROM monthly GROUP BY id, bucket
    )
    SELECT t.bucket, w.id, w.label, w.longitude, w.latitude, t.oil_bbl, t.gas_mcf, t.water_bbl,
        t.reporting_months, t.last_reported_month, t.reported_periods
    FROM totals t JOIN selected w USING (id)
    ORDER BY t.bucket, w.id
"""


class GulfHistoryVersionChanged(ResearchDataError):
    """Source files changed during a history frame read."""


def _period_window(period: str) -> tuple[date, date]:
    if not re.fullmatch(r"[0-9]{4}(?:-(?:0[1-9]|1[0-2]))?", period) or period.startswith("0000"):
        raise ValueError("Period must be YYYY or YYYY-MM.")
    year = int(period[:4])
    if len(period) == 4:
        return date(year, 1, 1), date(year, 12, 31)
    month = int(period[5:])
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _event_point(id_: str, label: str, longitude: float, latitude: float, event: str, day: date) -> dict:
    return {
        "id": id_,
        "label": label,
        "longitude": longitude,
        "latitude": latitude,
        "event": event,
        "event_date": day.isoformat(),
        **dict.fromkeys((*_VOLUMES, "reporting_months", "reported_periods")),
    }


def _coverage(first: date | None, last: date | None) -> dict:
    return {"start": first.isoformat() if first else None, "end": last.isoformat() if last else None}


def _summary(topic, points, cumulative):
    summary = {"record_count": len(points), **dict.fromkeys((*_VOLUMES, "reporting_months", "reported_periods"))}
    if topic == "production":
        if not cumulative:
            periods = sorted({month for point in points for month in point["reported_periods"]})
            summary.update(reporting_months=len(periods), reported_periods=periods)
        for volume in _VOLUMES:
            known = [point[volume] for point in points if point[volume] is not None]
            summary[volume] = sum(known) if known else None
    if topic == "platforms":
        for event in ("platform_installation", "platform_removal"):
            summary[event] = sum(row["event"] == event for row in points)
    return summary


def _production_point(row, cumulative):
    _, id_, label, longitude, latitude, oil, gas, water, count, latest, months = row
    return {
        "id": id_, "label": label, "longitude": longitude, "latitude": latitude,
        "event": "production", "event_date": None, "oil_bbl": oil, "gas_mcf": gas, "water_bbl": water,
        "reporting_months": count, "reported_periods": months,
        **({"last_reported_month": latest} if cumulative else {}),
    }


def _production_frames(rows, windows, cumulative):
    buckets = {bucket: list(group) for bucket, group in groupby(rows, key=itemgetter(0))}
    running = {}
    for start, _ in windows:
        points = [_production_point(row, cumulative) for row in buckets.get(start, [])]
        if cumulative:
            for point in points:
                api = point["id"]
                previous = running.get(api)
                if previous:
                    for volume in _VOLUMES:
                        if point[volume] is None:
                            point[volume] = previous[volume]
                        elif previous[volume] is not None:
                            point[volume] += previous[volume]
                    point["reporting_months"] += previous["reporting_months"]
                running[api] = point
            points = [running[api] for api in sorted(running)]
        yield points


def _event_evidence(topic: HistoryTopic, has_eor: bool) -> tuple[str, str]:
    if topic == "drilling":
        return "spud", """
            SELECT API_WELL_NUMBER AS id, try_cast(WELL_SPUD_DATE AS DATE) AS event_date
            FROM boreholes WHERE REGION_CODE = 'G'
        """
    if topic == "subsea":
        return "subsea_completion_reported", """
            SELECT API_WELL_NUMBER AS id, try_cast(BOREHOLE_STAT_DT AS DATE) AS event_date
            FROM eor WHERE upper(trim(EOR_OPERATION_CD)) = 'C'
                AND upper(trim(BOREHOLE_STAT_CD)) = 'COM'
                AND upper(trim(SUBSEA_COMPLETION_FLAG)) IN ('YES', 'Y')
        """

    code = "TA" if topic == "temporary" else "PA"
    label = "TEMPORARILY ABANDONED" if topic == "temporary" else "PERMANENTLY ABANDONED"
    borehole = f"""
        SELECT API_WELL_NUMBER AS id, try_cast(BOREHOLE_STAT_DT AS DATE) AS event_date
        FROM boreholes WHERE REGION_CODE = 'G'
            AND upper(trim(BOREHOLE_STAT_CD)) IN ('{code}', '{label}')
    """
    # The operation and the effective status are independent. A workover or
    # other operation can also end in temporary or permanent abandonment.
    reports = f"""
        SELECT API_WELL_NUMBER AS id, try_cast(BOREHOLE_STAT_DT AS DATE) AS event_date
        FROM eor WHERE upper(trim(BOREHOLE_STAT_CD)) IN ('{code}', '{label}')
    """
    return f"{topic}_abandonment", f"{borehole} UNION {reports}" if has_eor else borehole


class GulfHistoryRepository:
    def __init__(self, data_directory, args):
        self._directory = data_directory
        self.sources = Sources(data_directory)
        self.args = args
        self.platforms = None

    def structures(self):
        if self.platforms is None:
            path = self.sources.artifact("platforms/details.parquet")
            rows = self.sources._rows("SELECT id, payload FROM read_parquet(?) ORDER BY id", [str(path)])
            self.platforms = []
            for row in rows:
                props = json.loads(row["payload"])["platform"]
                if self.args.field and (props.get("field_code") or "").strip().upper() != self.args.field:
                    continue
                self.platforms.append(dict(props, id=row["id"]))
        return self.platforms

    def _snapshot(self, topic: HistoryTopic) -> tuple:
        if topic == "platforms":
            return _stamp(self._directory / "app_ready" / "current.json"), _stamp(self._directory / "pipeline_manifest.json")
        names = [_BOREHOLES]
        if topic == "production":
            names.append(_PRODUCTION)
        elif topic in _EOR_TOPICS:
            names.append(_EOR)
        return tuple(_stamp(self._directory / name) for name in names)

    def _platform_frame(self, start: date, end: date, bounds: Bounds) -> tuple[list[dict], dict]:
        west, south, east, north = bounds
        all_dates: list[date] = []
        points = []
        seen: set[tuple[str, str, date]] = set()
        for properties in self.structures():
            longitude, latitude = properties["longitude"], properties["latitude"]
            if not (-180 <= longitude <= 180 and -90 <= latitude <= 90):
                continue
            for field, event in (("install_date", "platform_installation"), ("removal_date", "platform_removal")):
                raw_date = properties[field]
                if not raw_date:
                    continue
                try:
                    day = date.fromisoformat(raw_date[:10])
                except ValueError:
                    continue
                id_ = properties["id"]
                key = (id_, event, day)
                if key in seen:
                    continue
                seen.add(key)
                all_dates.append(day)
                if start <= day <= end and west <= longitude <= east and south <= latitude <= north:
                    points.append(_event_point(
                        id_, properties["structure_name"] or id_, longitude, latitude, event, day,
                    ))
        points.sort(key=lambda point: (point["event_date"], point["id"], point["event"]))
        return points, _coverage(min(all_dates, default=None), max(all_dates, default=None))

    def _borehole_view(self, connection):
        boreholes = self._directory / _BOREHOLES
        check_map_coordinates(boreholes)
        headers = connection.read_parquet(str(boreholes))
        if self.args.field:
            connection.execute("SET VARIABLE selected_field = ?", [self.args.field])
            headers = headers.filter("upper(trim(FIELD)) = getvariable('selected_field')")
        if self.args.api:
            connection.execute("SET VARIABLE apis = ?", [self.args.api])
            headers = headers.filter("list_contains(getvariable('apis'), API_WELL_NUMBER)")
        headers.create_view("boreholes")

    def _well_events(
        self, topic: HistoryTopic, start: date, end: date, bounds: Bounds, has_eor: bool,
    ) -> tuple[list[dict], dict]:
        west, south, east, north = bounds
        with duckdb.connect() as connection:
            self._borehole_view(connection)
            if topic == "subsea" and not has_eor:
                return [], _coverage(None, None)
            if has_eor:
                connection.read_parquet(str(self._directory / _EOR)).create_view("eor")
            event, evidence = _event_evidence(topic, has_eor)
            connection.execute(f"CREATE TEMP VIEW evidence AS {evidence}")
            first, last = connection.execute(f"""
                WITH wells AS ({_WELL_LOCATIONS})
                SELECT min(event_date), max(event_date) FROM evidence JOIN wells USING (id)
                WHERE isfinite(event_date)
                """, [CANONICAL_API_WELL_NUMBER_PATTERN]).fetchone()
            rows = connection.execute(f"""
                WITH wells AS ({_WELL_LOCATIONS})
                SELECT DISTINCT id, label, longitude, latitude, event_date
                FROM evidence JOIN wells USING (id)
                WHERE {_IN_BOUNDS} AND event_date BETWEEN ? AND ?
                ORDER BY event_date, id
                """, [CANONICAL_API_WELL_NUMBER_PATTERN, west, east, south, north, start, end]).fetchall()
        return [_event_point(*row[:4], event, row[4]) for row in rows], _coverage(first, last)

    def _production_rows(self, start, end, bounds, cumulative, grain=None):
        path = self._directory / _PRODUCTION
        if not path.is_file():
            raise FileNotFoundError(f"{_PRODUCTION} is unavailable.")
        west, south, east, north = bounds
        parameters = [CANONICAL_API_WELL_NUMBER_PATTERN, west, east, south, north,
                      date.min if cumulative else start, end]
        bucket = "NULL::DATE" if grain is None else f"date_trunc('{grain}', month)::DATE"
        if grain and cumulative:
            # Fold the earlier well-months into the opening balance for the first period.
            bucket = f"greatest({bucket}, ?::DATE)"
            parameters.append(start)
        periods = "NULL" if cumulative else "list(strftime(month, '%Y-%m') ORDER BY month)"
        with duckdb.connect() as connection:
            self._borehole_view(connection)
            connection.read_parquet(str(path)).create_view("production")
            first, last = connection.execute("""
                SELECT date_trunc('month', min("Production Date"))::DATE, last_day(max("Production Date"))
                FROM production WHERE isfinite("Production Date")
                """).fetchone()
            rows = connection.execute(
                _PRODUCTION_FRAME.format(bucket=bucket, reported_periods=periods), parameters,
            ).fetchall()
        return rows, _coverage(first, last)

    def _events(self, topic, start, end, bounds, before):
        if topic == "platforms":
            return self._platform_frame(start, end, bounds)
        return self._well_events(topic, start, end, bounds, topic in _EOR_TOPICS and before[-1] is not None)

    def _metadata(self, topic, bounds, cumulative, before, coverage):
        if before != self._snapshot(topic):
            raise GulfHistoryVersionChanged("History sources changed during this request. Retry the query.")
        name, detail = _SOURCES[topic]
        eor_missing = topic in _EOR_TOPICS and before[-1] is None
        if eor_missing:
            name = "BSEE Borehole register" if topic != "subsea" else name
            detail += " End of Operations Reports are unavailable in the current publication."
        signature = hashlib.sha256(repr((topic, before)).encode()).hexdigest()[:20]
        return {
            "topic": topic, "bounds": bounds, **({"cumulative": True} if cumulative else {}),
            "source": {"name": name, "detail": detail, "eor_missing": eor_missing}, "coverage": coverage,
            "version": f"gulf-history-v1-{signature}",
        }

    def frame(self, topic: HistoryTopic, period: str, bounds: Bounds | None = None, cumulative: bool = False) -> dict:
        start, end = _period_window(period)
        before = self._snapshot(topic)
        if topic == "production":
            rows, coverage = self._production_rows(start, end, bounds or _WORLD, cumulative)
            points = [_production_point(row, cumulative) for row in rows]
        else:
            points, coverage = self._events(topic, date.min if cumulative else start, end, bounds or _WORLD, before)
        return {**self._metadata(topic, bounds, cumulative, before, coverage), "period": period,
                "window": _coverage(start, end), "summary": _summary(topic, points, cumulative), "rows": points}

    def batch(self, topic, periods, bounds, cumulative):
        if not periods or len(periods) > HISTORY_BATCH_LIMIT:
            raise ValueError(f"Request between 1 and {HISTORY_BATCH_LIMIT} periods")
        windows = [_period_window(period) for period in periods]
        monthly = len(periods[0]) == 7
        if not monthly and len(periods) > 4:
            raise ValueError("Request up to 4 annual periods")
        if any(len(period) != len(periods[0]) for period in periods) or any(
            earlier[1].toordinal() + 1 != later[0].toordinal() for earlier, later in zip(windows, windows[1:])
        ):
            raise ValueError("Batch periods must be consecutive and use the same granularity")
        start, end = windows[0][0], windows[-1][1]
        before = self._snapshot(topic)
        if topic == "production":
            rows, coverage = self._production_rows(start, end, bounds or _WORLD, cumulative, "month" if monthly else "year")
            frames = _production_frames(rows, windows, cumulative)
        else:
            events, coverage = self._events(topic, date.min if cumulative else start, end, bounds or _WORLD, before)
            dates = [row["event_date"] for row in events]
            frames = (events[0 if cumulative else bisect_left(dates, first.isoformat()):bisect_right(dates, last.isoformat())]
                      for first, last in windows)
        metadata = self._metadata(topic, bounds, cumulative, before, coverage)
        return metadata, ({"period": period, "window": _coverage(*window),
                           "summary": _summary(topic, points, cumulative), "rows": points}
                          for period, window, points in zip(periods, windows, frames, strict=True))


    def active(self, period, bounds, layer):
        start, end = _period_window(period)
        want_producers = layer != "platforms"
        before = self._snapshot("platforms") if layer != "wells" else None
        frame = None
        if want_producers:
            frame = self.frame("production", end.isoformat()[:7], bounds)
            latest = frame["coverage"]["end"]
            if len(period) == 4 and latest and latest.startswith(period) and latest < end.isoformat():
                frame = self.frame("production", latest[:7], bounds)
                end = date.fromisoformat(frame["window"]["end"])
        reports = frame["rows"] if frame else []
        producers = [dict(row, event="producing_well") for row in reports
                     if (row["oil_bbl"] or 0) > 0 or (row["gas_mcf"] or 0) > 0]
        platforms = []
        published = None
        undated = 0
        if layer != "wells":
            published = date.fromisoformat(self.sources.publication["completed_at"][:10])
            if (not frame or not latest or end.isoformat() > latest) and start <= published < end:
                end = published
            west, south, east, north = bounds or _WORLD
            if end <= published:
                for row in self.structures():
                    lon, lat = row["longitude"], row["latitude"]
                    if not (west <= lon <= east and south <= lat <= north):
                        continue
                    try:
                        install = date.fromisoformat((row["install_date"] or "")[:10])
                        removed = date.fromisoformat(row["removal_date"][:10]) if row["removal_date"] else None
                        if removed and removed < install:
                            raise ValueError
                    except ValueError:
                        undated += 1
                        continue
                    if install <= end and (not removed or removed > end):
                        point = _event_point(row["id"], row["structure_name"] or row["id"],
                                             lon, lat, "platform_in_place", install)
                        platforms.append(dict(point, removal_date=removed))
        if before is not None and before != self._snapshot("platforms"):
            raise GulfHistoryVersionChanged("Platform inventory changed. Retry the query.")
        signature = hashlib.sha256(repr((frame and frame["version"], before)).encode()).hexdigest()[:20]
        rows = platforms + producers
        return {
            "version": f"gulf-active-v1-{signature}",
            "topic": "active", "period": period, "snapshot_date": end, "month": end.isoformat()[:7],
            "coverage": {"production": frame["coverage"] if frame else None, "platforms_through": published},
            "summary": {"record_count": len(rows), "undated_platforms": undated,
                        "reporting_wells": len(reports) if frame else None,
                        "producing_wells": len(producers) if reports else None,
                        "platforms_in_place": len(platforms) if published and end <= published else None},
            "rows": rows,
        }


def change(a, b):
    delta = None if a is None or b is None else b - a
    return {"from": a, "to": b, "difference": delta, "percent": delta / a * 100 if a and delta is not None else None}


def compare(left, right):
    topic = left["topic"]
    metrics = {
        "production": ("record_count", *_VOLUMES),
        "platforms": ("platform_installation", "platform_removal"),
        "active": ("reporting_wells", "producing_wells", "platforms_in_place"),
    }.get(topic, ("record_count",))
    summary = {key: change(left["summary"][key], right["summary"][key]) for key in metrics}
    rows = []
    if topic == "production":
        a, b = ({r["id"]: r for r in frame["rows"]} for frame in (left, right))
        for api in sorted(a.keys() | b.keys()):
            first, last = a.get(api, {}), b.get(api, {})
            rows.append({"api": api, "reported_from": api in a, "reported_to": api in b,
                         "months_from": first.get("reported_periods"), "months_to": last.get("reported_periods"),
                         **{k: change(first.get(k), last.get(k)) for k in _VOLUMES}})
    else:
        rows = [dict(r, period=f["period"]) for f in (left, right) for r in f["rows"]]
    return {"from": {k: v for k, v in left.items() if k != "rows"},
            "to": {k: v for k, v in right.items() if k != "rows"}, "changes": summary, "rows": rows}


def register(commands, api_type):
    parser = commands.add_parser("history", help="Gulf events, monthly reports, active counts and period comparisons.")
    actions = parser.add_subparsers(dest="action", required=True)
    topics = (*get_args(HistoryTopic), "active")
    for action in ("period", "compare", "active", "cumulative", "batch"):
        sub = actions.add_parser(action)
        if action == "active":
            sub.set_defaults(topic="active")
        else:
            sub.add_argument("topic", choices=topics if action == "compare" else topics[:-1])
        if action == "batch":
            sub.add_argument("periods", nargs="+", help="Consecutive YYYY or YYYY-MM periods, oldest first")
            sub.add_argument("--cumulative", action="store_true", help="Include all available records through each period")
        else:
            sub.add_argument("period", help="YYYY or YYYY-MM")
        if action == "compare":
            sub.add_argument("to_period")
        sub.add_argument("--field", type=str.upper, help="Exact registered field code")
        sub.add_argument("--api", action="append", type=api_type)
        sub.add_argument("--bounds", nargs=4, type=float, metavar=("WEST", "SOUTH", "EAST", "NORTH"))
        sub.add_argument("--layer", choices=("both", "wells", "platforms"), default="both", help="Active snapshots only")
        sub.add_argument("--page", type=int, default=1)
        sub.add_argument("--page-size", type=int, default=50)
        if action != "compare":
            gulf_spatial.register(sub, history=True)
            if action != "active":
                sub.add_argument("--product", choices=gulf_spatial.PRODUCTS, help="Production metric (default oil_bbl)")


def run(args, data_dir, envelope):
    if args.page < 1 or args.page_size < 1:
        raise ValueError("Page and page size must be positive")
    if args.bounds:
        w, s, e, n = args.bounds
        if not (-180 <= w <= e <= 180 and -90 <= s <= n <= 90):
            raise ValueError("Expected ordered WGS84 bounds")
    topic = args.topic
    if args.api and topic == "active" and args.layer == "both":
        args.layer = "wells"
    if args.api and (topic == "platforms" or args.layer == "platforms"):
        raise ValueError("An API list selects wells only")
    if args.layer != "both" and topic != "active":
        raise ValueError("--layer applies to active only")
    product = getattr(args, "product", None)
    if product and (topic != "production" or not (args.grid_km or args.heatmap)):
        raise ValueError("--product applies to production grids and heatmaps only")
    metric = (product or "oil_bbl") if topic == "production" else "records"
    spatial = None if args.action == "compare" else gulf_spatial.options(args, metric, history=True)
    cumulative = args.action == "cumulative" or getattr(args, "cumulative", False)
    reader = GulfHistoryRepository(data_dir, args)
    warnings = []

    def check_source(metadata):
        if metadata["source"]["eor_missing"]:
            if topic == "subsea":
                raise ResearchDataError("EOR source unavailable for subsea completion history")
            warnings.append(metadata["source"]["detail"])

    def check_period(frame, coverage):
        if topic == "production" and (coverage["end"] or "") < frame["window"]["end"]:
            warnings.append(f"{frame['period']} extends beyond published production coverage.")

    def fetch(period):
        if topic == "active":
            snapshot = reader.active(period, args.bounds, args.layer)
            if args.layer != "wells" and snapshot["summary"]["platforms_in_place"] is None:
                warnings.append(f"{period} is outside the platform publication period.")
            if args.layer != "platforms" and snapshot["summary"]["reporting_wells"] == 0:
                warnings.append(f"No monthly reports in the selected population for {snapshot['month']}.")
            return snapshot
        frame = reader.frame(topic, period, args.bounds, cumulative)
        check_source(frame)
        check_period(frame, frame["coverage"])
        return frame

    def prepare(frame):
        if spatial:
            volume_scale = 120 if cumulative else 12 if len(frame["period"]) == 4 else 1
            frame.update(gulf_spatial.summarize(frame["rows"], unit=gulf_spatial.PRODUCTS.get(metric, ""),
                                                value_key=metric, volume_scale=volume_scale, **spatial))
        start = (args.page - 1) * args.page_size
        frame.update(total_count=len(frame["rows"]), rows=frame["rows"][start:start + args.page_size],
                     page=args.page, page_size=args.page_size)
        return frame

    if args.action == "batch":
        data, frames = reader.batch(topic, args.periods, args.bounds, cumulative)
        check_source(data)
        data["frames"] = []
        for frame in frames:
            check_period(frame, data["coverage"])
            data["frames"].append(prepare(frame))
    else:
        data = fetch(args.period)
        if args.action == "compare":
            if args.period == args.to_period:
                raise ValueError("Choose two different periods")
            other = fetch(args.to_period)
            if data.get("version") != other.get("version"):
                raise ResearchDataError("History inputs changed between the two periods")
            data = compare(data, other)
        prepare(data)
    keys = [] if topic == "platforms" or args.layer == "platforms" else ["boreholes"]
    if topic in ("active", "production") and keys:
        keys.append("production")
    if topic in ("subsea", "permanent", "temporary"):
        keys.append("eor_main")
    result = envelope("history." + args.action, vars(args), data, data_dir=data_dir, datasets=keys,
                      source_family="Gulf dated events and monthly reports", warnings=warnings,
                      join_identifier="Exact API with one valid wellhead or complex and structure number",
                      units={"oil_bbl": "bbl", "gas_mcf": "Mcf", "water_bbl": "bbl", "percent": "%"})
    if reader.platforms is not None:
        name = "platforms/details.parquet"
        result["provenance"]["datasets"].append(name)
        result["coverage"].append({"source": name, "status": "available", "family": "platforms",
                                   "required": True, "record_count": len(reader.platforms)})
    return result, 0
