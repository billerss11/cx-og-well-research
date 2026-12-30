"""Read the local BOEM anomaly publication for numerical spatial queries."""

from contextlib import closing, contextmanager
import json
import sqlite3

from pyproj import Transformer
from shapely import MultiLineString, Point, box, clip_by_rect, from_wkb, segmentize, transform, union_all
from shapely.errors import GEOSException

from spatial.geodesic import GEOD, point_bounds
from well_research_core import ResearchDataError


PUBLICATION = "seafloor/anomalies.sqlite3"
SOURCE_URL = (
    "https://services7.arcgis.com/G5Ma95RzqJRPKsWL/arcgis/rest/services/"
    "Seismic_Water_Bottom_Anomalies/FeatureServer/0"
)
SOURCE_CATALOG = "https://catalog.data.gov/dataset/seismic-water-bottom-anomalies"
SCHEMA_VERSION = 1
DEFAULT_WELL_RADIUS_M = 1_000
INTERPRETATION_NOTE = "Spatial overlap or proximity alone cannot establish a leak."
_PROVENANCE_FIELDS = ("source_name", "source_url", "source_updated_at", "downloaded_at", "source_count",
                      "unique_count", "repaired_count", "crs")


@contextmanager
def _publication(data_directory):
    path = data_directory / PUBLICATION
    if not path.is_file():
        raise ResearchDataError("The local BOEM anomaly publication is missing.")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")
            if connection.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise ResearchDataError("The local BOEM anomaly publication uses an unsupported schema.")
            row = connection.execute("SELECT metadata FROM publication").fetchone()
            metadata = json.loads(row["metadata"]) if row is not None else None
            if (not isinstance(metadata, dict) or metadata.get("crs") != "EPSG:4326"
                    or not {"source_url", "source_updated_at"} <= metadata.keys()):
                raise ResearchDataError("The local BOEM anomaly publication lacks WGS84 source metadata.")
            provenance = {key: metadata[key] for key in _PROVENANCE_FIELDS if key in metadata}
            yield connection, {**provenance, "catalog_url": SOURCE_CATALOG}
    except (OSError, sqlite3.DatabaseError, GEOSException, TypeError, ValueError) as error:
        raise ResearchDataError("The local BOEM anomaly publication is unreadable.") from error


def _candidates(connection, bounds):
    west, south, east, north = bounds
    rows = connection.execute("""
        SELECT a.id, a.properties, a.geometry
        FROM bounds AS b JOIN anomalies AS a ON a.id = b.id
        WHERE b.west <= ? AND b.east >= ? AND b.south <= ? AND b.north >= ?
        ORDER BY a.id
    """, (east, west, north, south))
    for row in rows:
        polygon = from_wkb(row["geometry"])
        if polygon is None or polygon.is_empty or polygon.geom_type not in {"Polygon", "MultiPolygon"}:
            raise ResearchDataError("The local BOEM anomaly publication contains an unreadable polygon.")
        yield row, polygon


def _record(connection, row, point):
    fields = {"title": "Title", "anomaly_type": "AnomalyType", "anomaly_class": "WaterBottomAnomalyClass",
              "description": "Description"}
    properties = json.loads(row["properties"])
    if not isinstance(properties, dict) or not set(fields.values()) <= properties.keys():
        raise ResearchDataError("The local BOEM anomaly publication contains incomplete source properties.")
    oid = row["id"]
    source_ids = connection.execute("SELECT id FROM anomalies WHERE canonical_id = ? ORDER BY id", (oid,))
    return {
        "object_id": oid, "source_object_ids": [item[0] for item in source_ids],
        **{field: properties[key] for field, key in fields.items()},
        "longitude": point.x, "latitude": point.y,
        "source_url": f"{SOURCE_URL}/query?objectIds={oid}&outFields=*&returnGeometry=false&f=pjson",
    }


def within_bounds(data_directory, bounds):
    area = box(*bounds)
    with _publication(data_directory) as (connection, provenance):
        rows = []
        for row, polygon in _candidates(connection, bounds):
            clipped = clip_by_rect(polygon, *bounds)
            if not clipped.is_valid:
                clipped = polygon.intersection(area)
            if clipped.area > 0:
                rows.append(_record(connection, row, clipped.representative_point()))
    return {"rows": rows, "provenance": provenance}


def pipeline_overlap(data_directory, lines, operation):
    # Node the original route parts so repeated or overlapping parts count once.
    route = union_all(MultiLineString(lines).geoms)
    if route.is_empty or route.length == 0:
        raise ResearchDataError("The selected pipeline segment has no usable mapped route.")
    with _publication(data_directory) as (connection, provenance):
        rows, intersections = [], []
        for row, polygon in _candidates(connection, route.bounds):
            shared = route.intersection(polygon)
            if shared.is_empty:
                continue
            overlap = GEOD.geometry_length(shared)
            rows.append({**_record(connection, row, shared.representative_point()), "overlap_m": overlap,
                         "relation": "overlap" if overlap > 0 else "touch"})
            intersections.append(shared)
        rows.sort(key=lambda row: (-row["overlap_m"], row["object_id"]))
    return {"rows": rows, "unique_overlap_m": GEOD.geometry_length(union_all(intersections)),
            "horizontal_operation": operation, "provenance": provenance}


def well_proximity(data_directory, origin, radius_m, operation):
    longitude, latitude = origin
    project = Transformer.from_pipeline(
        f"+proj=aeqd +lat_0={latitude} +lon_0={longitude} +ellps=WGS84 +units=m"
    ).transform
    center = Point(origin)
    projected_center = Point(0, 0)
    with _publication(data_directory) as (connection, provenance):
        rows = []
        for row, polygon in _candidates(connection, point_bounds(origin, radius_m)):
            distance = 0.0
            if not polygon.covers(center):
                local = transform(segmentize(polygon, 0.002), project, interleaved=False)
                distance = projected_center.distance(local)
            if distance <= radius_m:
                rows.append({**_record(connection, row, polygon.representative_point()), "distance_m": distance})
        rows.sort(key=lambda row: (row["distance_m"], row["object_id"]))
    return {"rows": rows, "radius_m": radius_m, "wellhead_longitude": longitude, "wellhead_latitude": latitude,
            "horizontal_operation": operation, "provenance": provenance}
