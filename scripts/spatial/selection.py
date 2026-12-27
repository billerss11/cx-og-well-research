"""Gulf area and distance selection on published boreholes and survey geometry."""

from __future__ import annotations

import math
from itertools import groupby
from pathlib import Path
from typing import Annotated, Literal

import duckdb
import numpy as np
import shapely
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pyproj import Transformer

from .geodesic import (
    DISTANCE_TOLERANCE_M, BufferedSegments, GeodesicSegments, LonLat, densify, point_bounds,
)
from well_research_msl import check_map_coordinates


Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]
Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
Position = tuple[Longitude, Latitude]
Geometry = Literal["surface", "bottom", "trajectory"]
Distance = Annotated[float, Field(gt=0, allow_inf_nan=False)]
_POINT_BOUNDARY_TOLERANCE_M = 1e-6
_TO_WEB_MERCATOR = Transformer.from_crs(4326, 3857, always_xy=True)
_FROM_WEB_MERCATOR = Transformer.from_crs(3857, 4326, always_xy=True)
# Keep points on the projected edge despite sub-micrometre projection roundoff.
_POLYGON_EDGE_TOLERANCE_M = 1e-7


def _mercator_points(points: list[LonLat]) -> np.ndarray:
    lon, lat = np.asarray(points, dtype=float).T
    if len(points) == 1:
        return np.asarray([_TO_WEB_MERCATOR.transform(float(lon[0]), float(lat[0]))])
    return np.column_stack(_TO_WEB_MERCATOR.transform(lon, lat))


class _SpatialSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    geometry: Geometry = "surface"


class RectangleSelection(_SpatialSelection):
    kind: Literal["rectangle"] = "rectangle"
    bounds: tuple[Longitude, Latitude, Longitude, Latitude]

    @field_validator("bounds")
    @classmethod
    def ordered_bounds(cls, bounds):
        west, south, east, north = bounds
        if west > east or south > north:
            raise ValueError("Rectangle bounds must be ordered west, south, east, north.")
        return bounds


class PolygonSelection(_SpatialSelection):
    kind: Literal["polygon"] = "polygon"
    points: list[Position] = Field(min_length=3, max_length=1_000)

    @field_validator("points")
    @classmethod
    def valid_polygon(cls, points):
        polygon = shapely.Polygon(_mercator_points(points))
        if not polygon.is_valid or polygon.area == 0:
            raise ValueError("Draw a polygon with three distinct vertices and edges that do not cross.")
        return points


class RadiusSelection(_SpatialSelection):
    kind: Literal["radius"] = "radius"
    center: Position
    radius_m: Distance


class BufferSelection(_SpatialSelection):
    kind: Literal["buffer"] = "buffer"
    distance_m: Distance
    points: list[Position] | None = Field(default=None, min_length=2, max_length=1_000)
    segment_number: int | None = Field(default=None, gt=0, le=2_147_483_647)

    @model_validator(mode="after")
    def one_line_source(self):
        if (self.points is None) == (self.segment_number is None):
            raise ValueError("Choose a pipeline segment or draw a line for the corridor.")
        if self.points is not None and len(set(self.points)) < 2:
            raise ValueError("Draw a line with at least two distinct points.")
        return self


SpatialSelection = Annotated[
    RectangleSelection | PolygonSelection | RadiusSelection | BufferSelection,
    Field(discriminator="kind"),
]


def _rectangle(bounds):
    west, south, east, north = bounds
    if west == east and south == north:
        return shapely.Point(west, south)
    if west == east or south == north:
        return shapely.LineString([(west, south), (east, north)])
    return shapely.box(*bounds)


def _axis_point(row: dict, geometry: Geometry) -> LonLat | None:
    x, y = (row["longitude"], row["latitude"]) if geometry == "surface" else (
        row["bottom_longitude"], row["bottom_latitude"],
    )
    if x is None or y is None or not (-180 <= x <= 180 and -90 <= y <= 90):
        return None
    return x, y


def _trajectory_parts(directory: Path, apis: list[str], bounds, *, arc_search: bool):
    """Scan four columns and materialize stations only for wells near the selection."""
    path = directory / "df_azimuth.parquet"
    check_map_coordinates(path)
    west, south, east, north = bounds
    # Display coordinates in this Gulf publication span at most 16.3 degrees of longitude.
    # An ellipsoidal arc between any two can bow north of its endpoints by <0.5 degrees.
    margin = 0.5 if arc_search else 0.0
    with duckdb.connect() as connection:
        query = connection.execute(
            """
            WITH candidates AS (
                SELECT "API Number" AS api
                FROM read_parquet(?)
                WHERE "API Number" IN (SELECT UNNEST(?))
                  AND Longitude_WGS84 BETWEEN -180 AND 180
                  AND Latitude_WGS84 BETWEEN -90 AND 90
                  AND ISFINITE(MD)
                GROUP BY 1
                HAVING MIN(Longitude_WGS84) <= ? AND MAX(Longitude_WGS84) >= ?
                   AND MIN(Latitude_WGS84) <= ? AND MAX(Latitude_WGS84) >= ?
            )
            SELECT "API Number", Longitude_WGS84, Latitude_WGS84, MD
            FROM read_parquet(?, file_row_number = true)
            SEMI JOIN candidates ON "API Number" = candidates.api
            ORDER BY "API Number", file_row_number
            """,
            [str(path), apis, east, west, north + margin, south - margin, str(path)],
        )
        for api, rows in groupby(iter(query.fetchone, None), key=lambda row: row[0]):
            parts, current = [], []
            for _, x, y, md in rows:
                if (
                    x is not None and y is not None and md is not None and math.isfinite(md)
                    and -180 <= x <= 180 and -90 <= y <= 90
                ):
                    current.append((x, y))
                elif current:
                    parts.append(current)
                    current = []
            if current:
                parts.append(current)
            if parts:
                yield api, parts


def _buffer_track(parts, buffer: BufferedSegments, *, first_match: bool) -> tuple[LonLat, LonLat, float] | None:
    """Compare nearby arcs in both directions and detect segment interiors crossing."""
    track = GeodesicSegments.from_lines([densify(part, 2_000) for part in parts])
    source = buffer.segments
    track_lines = shapely.linestrings(np.stack((track.starts, track.ends), axis=1))
    ti, si = buffer.tree.query(track_lines)
    if not len(ti):
        return None
    source_lines = shapely.linestrings(np.stack((source.starts[si], source.ends[si]), axis=1))
    intersecting = np.flatnonzero(shapely.intersects(track_lines[ti], source_lines))
    if len(intersecting):
        index = intersecting[0]
        point = tuple(track_lines[ti[index]].intersection(source_lines[index]).representative_point().coords[0])
        return point, point, 0.0

    a, b, c, d = track.starts[ti], track.ends[ti], source.starts[si], source.ends[si]
    ac, ad, bc, bd = (track.distances_from(x, y) for x, y in ((a, c), (a, d), (b, c), (b, d)))
    if first_match:
        for track_ends, source_ends, distances in ((a, c, ac), (a, d, ad), (b, c, bc), (b, d, bd)):
            index = int(distances.argmin())
            distance = float(distances[index])
            if distance <= buffer.distance_m + DISTANCE_TOLERANCE_M:
                return tuple(map(float, track_ends[index])), tuple(map(float, source_ends[index])), distance
    upper = min(buffer.distance_m, float(np.minimum.reduce((ac, ad, bc, bd)).min()))
    # For any pair of points on the arcs, each pair of opposite endpoints is no farther
    # apart in total than both arc lengths plus twice the distance between the points.
    lower = (np.maximum(ac + bd, ad + bc) - track.length[ti] - source.length[si]) / 2
    options = [
        (source, si, a, ac, ad), (source, si, b, bc, bd),
        (track, ti, c, ac, bc), (track, ti, d, ad, bd),
    ]
    best = None
    for arcs, indices, origins, start, end in options:
        limit = upper + DISTANCE_TOLERANCE_M
        # A point on the arc can only improve the result if both endpoint distances allow it.
        keep = (lower <= limit) & (start + end - arcs.length[indices] <= 2 * limit)
        if not np.any(keep):
            continue
        feet, distances = arcs.nearest_points(indices[keep], origins[keep], start[keep], end[keep])
        index = int(distances.argmin())
        distance = float(distances[index])
        if distance <= upper + DISTANCE_TOLERANCE_M and (best is None or distance < best[2]):
            point, foot = tuple(map(float, origins[keep][index])), tuple(map(float, feet[index]))
            best = (point, foot, distance) if arcs is source else (foot, point, distance)
            if first_match:
                return best
            upper = min(upper, distance)
    return best


def _distance_row(row, point: LonLat, origin: LonLat, distance: float):
    return {**row, "spatial_distance_m": distance, "spatial_point": point, "spatial_origin": origin}


def filter_spatial_rows(
    rows: list[dict], selection: SpatialSelection, *, data_directory: Path,
    pipeline_lines: list[list[LonLat]] | None = None,
    first_track_match: bool = False,
) -> list[dict]:
    """Select unique APIs, optionally stopping at the first hit on a corridor track."""
    if not rows:
        return []
    area = area_bounds = radius = buffer = None
    projected = isinstance(selection, PolygonSelection)
    if isinstance(selection, RectangleSelection):
        area = _rectangle(selection.bounds)
        area_bounds = selection.bounds
    elif projected:
        area = shapely.Polygon(_mercator_points(selection.points)).buffer(_POLYGON_EDGE_TOLERANCE_M)
        area_bounds = shapely.MultiPoint(selection.points).bounds
    elif isinstance(selection, RadiusSelection):
        radius = selection
    else:
        lines = pipeline_lines if selection.segment_number is not None else [selection.points]
        if not lines or not any(len(line) > 1 for line in lines):
            raise ValueError("The corridor requires at least one valid line segment.")
        buffer = BufferedSegments(lines, selection.distance_m)

    rows_by_api = {}
    for row in rows:
        rows_by_api.setdefault(row["api"], row)
    hits = []
    if selection.geometry == "trajectory":
        bounds = area_bounds if area is not None else (
            point_bounds(radius.center, radius.radius_m + DISTANCE_TOLERANCE_M) if radius is not None
            else shapely.total_bounds(buffer.tree.geometries)
        )
        if area is not None:
            shapely.prepare(area)
        for api, parts in _trajectory_parts(data_directory, list(rows_by_api), bounds, arc_search=area is None):
            row = rows_by_api[api]
            if area is not None:
                for part in parts:
                    coords = _mercator_points(part) if projected else part
                    geometry = shapely.LineString(coords) if len(part) >= 2 else shapely.Point(coords[0])
                    intersection = area.intersection(geometry)
                    if not intersection.is_empty:
                        point = intersection.representative_point().coords[0]
                        if projected:
                            point = _FROM_WEB_MERCATOR.transform(*point) if len(part) >= 2 else part[0]
                        hits.append({**row, "spatial_point": point})
                        break
            elif radius is not None:
                matches = GeodesicSegments.from_lines(parts).closest(radius.center, limit=radius.radius_m)
                if matches:
                    _, point, distance = min(matches, key=lambda match: (match[2], match[0]))
                    hits.append(_distance_row(row, point, radius.center, distance))
            else:
                match = _buffer_track(parts, buffer, first_match=first_track_match)
                if match is not None:
                    hits.append(_distance_row(row, *match))
    else:
        points = [(row, point) for row in rows_by_api.values() if (point := _axis_point(row, selection.geometry)) is not None]
        if points and area is not None:
            shapely.prepare(area)
            positions = [point for _, point in points]
            coords = _mercator_points(positions) if projected else positions
            mask = shapely.covers(area, shapely.points(coords))
            hits = [
                ({**row, "spatial_point": point} if selection.geometry == "bottom" else row)
                for (row, point), covered in zip(points, mask, strict=True) if covered
            ]
        elif points and radius is not None:
            coords = np.asarray([point for _, point in points])
            distances = GeodesicSegments.distances_from(radius.center, coords)
            hits = [
                _distance_row(row, point, radius.center, float(distance))
                for (row, point), distance in zip(points, distances, strict=True)
                if distance <= radius.radius_m + _POINT_BOUNDARY_TOLERANCE_M
            ]
        elif points and buffer is not None:
            point_indices, buffer_indices = buffer.tree.query(shapely.points([point for _, point in points]))
            pairs = sorted(zip(point_indices, buffer_indices))
            for index, candidates in groupby(pairs, key=lambda pair: pair[0]):
                row, point = points[index]
                match = buffer.closest(point, np.asarray([pair[1] for pair in candidates]))
                if match is not None:
                    hits.append(_distance_row(row, point, match[1], match[2]))

    if radius is not None or buffer is not None:
        hits.sort(key=lambda row: (row["spatial_distance_m"], row["api"]))
    return hits
