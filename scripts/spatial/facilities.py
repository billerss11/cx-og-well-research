"""Nearest locally published platforms and pipelines on the WGS84 ellipsoid."""

from __future__ import annotations

import hashlib
from functools import lru_cache
from threading import Lock

import numpy as np

from well_research_current import ResearchDataError

from .geodesic import DISTANCE_TOLERANCE_M, GeodesicSegments, LonLat, circle_bounds, point_bounds


_SNAPSHOT_LOCK = Lock()


class FacilityVersionChanged(ResearchDataError):
    """A source geodatabase changed while the selection was in progress."""


def _valid_positions(points: np.ndarray) -> bool:
    return bool(points.size and np.all(np.abs(points) <= [180, 90]))


def _pipeline_parts(geometry):
    if geometry is None:
        return []
    if geometry["type"] == "LineString":
        parts = [geometry["coordinates"]]
    elif geometry["type"] == "MultiLineString":
        parts = geometry["coordinates"]
    else:
        return []
    parts = [np.asarray(part, dtype=float)[:, :2] for part in parts if len(part) >= 2]
    return parts if all(_valid_positions(part) for part in parts) else []


class _PipelineIndex:
    def __init__(self, records: list[dict]):
        starts, ends, owners = [], [], []
        self.available = np.zeros(len(records), dtype=bool)
        self.anchors = np.full((len(records), 2), np.nan)
        for index, record in enumerate(records):
            parts = _pipeline_parts(record["geometry"])
            if parts:
                self.available[index] = True
                self.anchors[index] = parts[0][0]
            for part in parts:
                starts.append(part[:-1])
                ends.append(part[1:])
                owners.append(np.full(len(part) - 1, index, dtype=np.int64))
        self.segments = GeodesicSegments(
            np.vstack(starts) if starts else [], np.vstack(ends) if ends else [],
            np.concatenate(owners) if owners else [],
        )
        # Every point on an arc is within half its length of its midpoint.
        radius = self.segments.length / 2
        mid = self.segments.points_at(np.arange(len(radius)), radius)
        self.west, self.south, self.east, self.north = circle_bounds(mid, radius).T
        self.records = [{key: value for key, value in row.items() if key != "geometry"} for row in records]

    def nearest(self, origin: LonLat, included: np.ndarray) -> list[dict]:
        eligible = included & self.available
        if not np.any(eligible):
            return []
        upper = float(GeodesicSegments.distances_from(origin, self.anchors[eligible]).min())
        west, south, east, north = point_bounds(origin, upper + DISTANCE_TOLERANCE_M)
        candidates = np.flatnonzero(
            eligible[self.segments.owners] & (self.west <= east) & (self.east >= west)
            & (self.south <= north) & (self.north >= south)
        )
        closest = {}
        for index, point, distance in self.segments.closest(origin, candidates, limit=upper):
            row = self.records[index]
            key = row["segment_number"]
            match = closest.get(key)
            if match is None or distance < match["distance_m"]:
                closest[key] = {**row, "point": point, "distance_m": distance, "source": "BOEM Pipelines"}
        return [closest[key] for key in sorted(closest)]


class _PlatformIndex:
    def __init__(self, records: list[dict]):
        self.records = [{key: value for key, value in row.items() if key != "geometry"} for row in records]
        self.positions = np.full((len(records), 2), np.nan)
        for index, record in enumerate(records):
            geometry = record["geometry"]
            if geometry is not None and geometry["type"] == "Point":
                point = np.asarray(geometry["coordinates"][:2], dtype=float)
                if point.shape == (2,) and _valid_positions(point):
                    self.positions[index] = point
        self.available = np.isfinite(self.positions).all(axis=1)

    def nearest(self, origin: LonLat, included: np.ndarray) -> list[dict]:
        indices = np.flatnonzero(included & self.available)
        if not len(indices):
            return []
        distances = GeodesicSegments.distances_from(origin, self.positions[indices])
        order = np.argsort(distances, kind="stable")
        closest = {}
        for index in order[distances[order] <= distances[order[0]] + DISTANCE_TOLERANCE_M]:
            location = indices[index]
            row = self.records[location]
            key = row["complex_id"], row["structure_number"]
            closest.setdefault(key, {
                **row, "point": tuple(map(float, self.positions[location])),
                "distance_m": float(distances[index]), "source": "BOEM Platforms",
            })
        return [closest[key] for key in sorted(closest)]


@lru_cache(maxsize=2)
def _snapshot(pipelines, platforms, versions):
    pipeline_operation, pipeline_rows = pipelines.facility_geometry() if versions[0] is not None else (None, [])
    platform_operation, platform_rows = platforms.facility_geometry() if versions[1] is not None else (None, [])
    return _PipelineIndex(pipeline_rows), _PlatformIndex(platform_rows), pipeline_operation, platform_operation


def facility_versions(pipelines, platforms) -> tuple:
    def version(source):
        try:
            return source.facility_geometry_version()
        except FileNotFoundError:
            return None

    return version(pipelines), version(platforms)


def facility_snapshot(pipelines, platforms):
    """Share the same facility geometry between nearest queries and A–B sections."""
    versions = facility_versions(pipelines, platforms)
    with _SNAPSHOT_LOCK:
        return versions, _snapshot(pipelines, platforms, versions)


def nearest_facilities(
    pipelines, platforms, origin: LonLat, *, scope: str,
    pipeline_status: str | None, pipeline_products: list[str], pipeline_company: str | None,
    platform_scope: str | None = None,
) -> dict:
    versions, (pipes, structures, pipe_operation, platform_operation) = facility_snapshot(pipelines, platforms)
    if None in versions:
        raise FileNotFoundError("Nearest facility searches require both pipeline and platform geodatabases.")

    products = {product.casefold() for product in pipeline_products}
    status = pipeline_status.casefold() if pipeline_status else None
    company = pipeline_company.casefold() if pipeline_company else None
    active = scope == "active"
    pipeline_filter = np.array([
        (not active or str(row["status"]).casefold() == "act")
        and (status is None or status == str(row["status"]).casefold())
        and (not products or str(row["product"]).casefold() in products)
        and (company is None or company in str(row["company"] or "").casefold())
        for row in pipes.records
    ], dtype=bool)
    platform_scope = platform_scope or scope
    platform_filter = np.array([
        platform_scope == "all" or row["status"] == "active" for row in structures.records
    ], dtype=bool)
    nearest_pipelines = pipes.nearest(origin, pipeline_filter)
    nearest_platforms = structures.nearest(origin, platform_filter)
    if versions != facility_versions(pipelines, platforms):
        raise FacilityVersionChanged("Facility geometry changed. Retry the query.")

    excluded = {
        "pipelines": len({pipes.records[i]["segment_number"] for i in np.flatnonzero(pipeline_filter & ~pipes.available)}),
        "platforms": len({
            (structures.records[i]["complex_id"], structures.records[i]["structure_number"])
            for i in np.flatnonzero(platform_filter & ~structures.available)
        }),
    }
    warnings = []
    if excluded["pipelines"] or excluded["platforms"]:
        warnings.append("Excluded facilities with missing geometry or coordinates outside the supported operation.")
    operations = sorted({operation for operation in (pipe_operation, platform_operation) if operation})
    version = hashlib.sha256(repr((versions, operations)).encode()).hexdigest()[:16]
    return {
        "origin": origin, "distance_unit": "m", "scope": scope, "facility_version": version,
        "horizontal_operation": ", ".join(operations) if operations else None,
        "filters": {
            "pipeline_status": pipeline_status or ("ACT" if active else None),
            "pipeline_products": pipeline_products, "pipeline_company": pipeline_company,
            "platform_status": platform_scope,
        },
        "platforms": nearest_platforms, "pipelines": nearest_pipelines,
        "excluded": excluded, "warnings": warnings,
    }
