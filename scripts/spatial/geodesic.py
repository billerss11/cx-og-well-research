"""Distances and candidate bounds for WGS84 geographic segments."""

from __future__ import annotations

from math import ceil

import numpy as np
import shapely
from pyproj import Geod


LonLat = tuple[float, float]
Bounds = tuple[float, float, float, float]
GEOD = Geod(ellps="WGS84")
DISTANCE_TOLERANCE_M = 0.001


def point_bounds(point: LonLat, distance_m: float) -> Bounds:
    """Contain a geodesic circle using conservative degree-to-metre bounds."""
    return tuple(map(float, circle_bounds(np.asarray([point], dtype=float), distance_m)[0]))


def circle_bounds(points: np.ndarray, distance_m) -> np.ndarray:
    lon, lat = points.T
    delta_lat = np.asarray(distance_m) / 110_000
    south, north = np.maximum(-90.0, lat - delta_lat), np.minimum(90.0, lat + delta_lat)
    max_abs_lat = np.maximum(np.abs(south), np.abs(north))
    delta_lon = np.full_like(lon, np.inf)
    np.divide(delta_lat, np.cos(np.deg2rad(max_abs_lat)), out=delta_lon, where=max_abs_lat < 90)
    west, east = lon - delta_lon, lon + delta_lon
    wraps = (west < -180) | (east > 180)
    return np.column_stack((np.where(wraps, -180, west), south, np.where(wraps, 180, east), north))


def densify(line: list[LonLat], step_m: float) -> list[LonLat]:
    """Retain source vertices and subdivide long arcs for spatial indexing."""
    if not line:
        return []
    coordinates = [line[0]]
    for start, end in zip(line, line[1:]):
        if start == end:
            continue
        _, _, length = GEOD.inv(*start, *end)
        extra = ceil(length / step_m) - 1
        if extra > 0:
            coordinates.extend(GEOD.npts(*start, *end, extra))
        coordinates.append(end)
    return coordinates


class GeodesicSegments:
    """Compute point-to-arc minima and retain the source segment's identity."""

    def __init__(self, starts, ends, owners=None):
        self.starts = np.asarray(starts, dtype=float).reshape(-1, 2)
        self.ends = np.asarray(ends, dtype=float).reshape(-1, 2)
        self.owners = np.asarray(owners, dtype=np.int64) if owners is not None else np.arange(len(self.starts))
        if len(self.starts) == 1:
            azimuth, _, length = GEOD.inv(*self.starts[0].tolist(), *self.ends[0].tolist())
            self.azimuth, self.length = np.asarray([azimuth]), np.asarray([length])
        else:
            self.azimuth, _, self.length = GEOD.inv(*self.starts.T, *self.ends.T)

    @classmethod
    def from_lines(cls, lines):
        starts, ends = [], []
        for line in lines:
            if len(line) == 1:
                starts.append(line[0])
                ends.append(line[0])
            elif len(line) >= 2:
                starts.extend(line[:-1])
                ends.extend(line[1:])
        return cls(starts, ends)

    def closest(self, origin: LonLat, indices=None, *, limit: float = float("inf")) -> list[tuple[int, LonLat, float]]:
        """Return segment minima tied within one millimetre of the closest result."""
        if indices is None:
            indices = np.arange(len(self.starts))
        if not len(indices):
            return []
        starts, ends = self.starts[indices], self.ends[indices]
        start_distances = self.distances_from(origin, starts)
        end_distances = self.distances_from(origin, ends)
        upper = min(limit, float(np.minimum(start_distances, end_distances).min()))
        # By the triangle inequality d(P,A)+d(P,B) <= 2*d(P,Q)+d(A,B) for every Q on arc A-B.
        candidates = start_distances + end_distances - self.length[indices] <= 2 * (upper + DISTANCE_TOLERANCE_M)
        if not np.any(candidates):
            return []

        indices = indices[candidates]
        origins = np.broadcast_to(origin, (len(indices), 2))
        nearest, distance = self.nearest_points(
            indices, origins, start_distances[candidates], end_distances[candidates],
        )
        best = min(float(distance.min()), limit)
        return [
            (int(self.owners[index]), (float(point[0]), float(point[1])), float(metres))
            for index, point, metres in zip(indices, nearest, distance, strict=True)
            if metres <= best + DISTANCE_TOLERANCE_M
        ]

    def nearest_points(self, indices, origins, start_distance, end_distance):
        """Refine equal-length arrays of candidate arc and origin pairs."""
        closer_end = end_distance < start_distance
        distance = np.minimum(start_distance, end_distance)
        nearest = np.where(closer_end[:, None], self.ends[indices], self.starts[indices])

        # Over each short geodesic arc, minimize inverse ellipsoidal distance along chainage.
        keep = self.length[indices] > DISTANCE_TOLERANCE_M
        if np.any(keep):
            active = indices[keep]
            active_origins = origins[keep]
            low, high = np.zeros(len(active)), self.length[active].copy()
            while np.max(high - low) > DISTANCE_TOLERANCE_M:
                third = (high - low) / 3
                left, right = low + third, high - third
                left_distance = self.distances_from(active_origins, self.points_at(active, left))
                right_distance = self.distances_from(active_origins, self.points_at(active, right))
                left_nearer = left_distance <= right_distance
                low = np.where(left_nearer, low, left)
                high = np.where(left_nearer, right, high)
            interior = self.points_at(active, (low + high) / 2)
            interior_distance = self.distances_from(active_origins, interior)
            improves = interior_distance < distance[keep]
            replace = np.flatnonzero(keep)[improves]
            nearest[replace] = interior[improves]
            distance[replace] = interior_distance[improves]
        return nearest, distance

    @staticmethod
    def distances_from(origin: LonLat | np.ndarray, points: np.ndarray) -> np.ndarray:
        origins = np.broadcast_to(origin, points.shape)
        if len(points) == 1:
            return np.asarray([GEOD.inv(*origins[0].tolist(), *points[0].tolist())[2]])
        lon, lat = origins.T.copy()
        return np.asarray(GEOD.inv(lon, lat, *points.T)[2])

    def points_at(self, indices, chainage) -> np.ndarray:
        if len(indices) == 1:
            index = indices[0]
            lon, lat, _ = GEOD.fwd(*self.starts[index].tolist(), float(self.azimuth[index]), float(chainage[0]))
            return np.asarray([[lon, lat]])
        lon, lat, _ = GEOD.fwd(*self.starts[indices].T, self.azimuth[indices], chainage)
        return np.column_stack((lon, lat))


class BufferedSegments:
    """Index arcs by conservative per-leg bounds for 500 m and other corridors."""

    def __init__(self, lines: list[list[LonLat]], distance_m: float):
        self.distance_m = distance_m
        self.lines = [densify(line, 2_000) for line in lines]
        self.segments = GeodesicSegments.from_lines(self.lines)
        radius = self.segments.length / 2
        mids = self.segments.points_at(np.arange(len(radius)), radius)
        extents = circle_bounds(mids, radius + distance_m + DISTANCE_TOLERANCE_M)
        self.tree = shapely.STRtree(shapely.box(*extents.T))

    def closest(self, point: LonLat, indices=None) -> tuple[int, LonLat, float] | None:
        candidates = self.tree.query(shapely.Point(point)) if indices is None else indices
        results = self.segments.closest(point, candidates, limit=self.distance_m)
        return min(results, key=lambda match: (match[2], match[0]), default=None)
