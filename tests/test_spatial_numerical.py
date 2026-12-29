from argparse import ArgumentParser

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from cx_og_research import _envelope
from spatial.crossings import TangentPlane, survey_seabed, terrain_triangles
from spatial.facilities import nearest_facilities
from spatial.geodesic import GEOD
from spatial.profile import summarize_profile
from spatial.section import SectionLine
from spatial.selection import BufferSelection, PolygonSelection, RadiusSelection, filter_spatial_rows
from well_research_spatial import register, run


def _query(data_dir, *arguments):
    parser = ArgumentParser()
    register(parser.add_subparsers(dest="group"))
    result, code = run(parser.parse_args(["spatial", *arguments]), data_dir, _envelope)
    assert code == 0
    return result


def test_native_point_profile_and_grid(tmp_path):
    raw = tmp_path / "unzipped"
    raw.mkdir()
    tif = raw / "GEBCO_2025_Gulf.cog.tif"
    elevations = np.array([[-14, -12, -10], [-24, -22, -20], [-34, -32, -30]], dtype=np.float32)
    with rasterio.open(
        tif, "w", driver="GTiff", width=3, height=3, count=1, dtype="float32",
        crs="EPSG:4326", transform=from_origin(-93, 28, 0.001, 0.001),
    ) as raster:
        raster.write(elevations, 1)

    point = _query(tmp_path, "point", "-92.9985", "27.9985", "--source", "gebco")
    sample = point["data"]["sample"]
    assert (sample["row"], sample["col"], sample["depth_m"]) == (1, 1, 22)
    assert sample["slope_deg"] > 0
    assert point["coverage"][0]["status"] == "available"

    vertices = ("--point", "-92.9995", "27.9985", "--point", "-92.9975", "27.9985")
    distance = _query(tmp_path, "distance", *vertices)["data"]["distance_m"]
    profile = _query(tmp_path, "profile", *vertices, "--source", "gebco", "--spacing-m", "100")["data"]
    assert profile["distance_m"] == distance
    assert [row["distance_m"] for row in profile["samples"]] == [0, 100, distance]
    assert profile["samples"][-1]["elevation_m"] == -20
    assert "coordinates" not in profile["parts"][0]

    grid = _query(tmp_path, "grid", "--bounds", "-92.9995", "27.9975", "-92.9975", "27.9995", "--size", "9",
                  "--source", "gebco")["data"]
    assert len(grid["samples"]) == 81
    assert grid["valid_sample_count"] == 81
    assert (grid["samples"][0]["elevation_m"], grid["samples"][-1]["elevation_m"]) == (-14, -30)
    outside = _query(tmp_path, "grid", "--bounds", "-93.3", "27.7", "-93.2", "27.8", "--size", "9", "--source", "gebco")
    assert outside["data"]["valid_sample_count"] == 0
    assert "No local terrain samples cover the supplied grid." in outside["warnings"]


def test_unconverted_bluetopo_reports_msl_coverage_separately(tmp_path, monkeypatch):
    from spatial.terrain import Bathymetry

    def elevations(self, longitudes, latitudes, source):
        return np.full(longitudes.shape, -20, dtype=np.float32), np.full(longitudes.shape, 4, dtype=np.uint8)

    monkeypatch.setattr(Bathymetry, "grid", elevations)
    result = _query(tmp_path, "grid", "--bounds", "-93", "27", "-92", "28", "--size", "9", "--source", "bluetopo")
    grid = result["data"]
    assert grid["valid_sample_count"] == grid["unconverted"] == 81
    assert grid["msl_valid_sample_count"] == 0
    assert grid["samples"][0]["msl_elevation_m"] is None
    assert "VDatum coverage is missing for 81 BlueTopo grid samples." in result["warnings"]


def test_radius_corridor_and_polygon_use_selected_well_position(tmp_path):
    center = (-92.0, 27.8)
    edge = GEOD.fwd(*center, 90, 500)[:2]
    rows = [{
        "api": "608074008700", "longitude": -91.98, "latitude": 27.8,
        "bottom_longitude": edge[0], "bottom_latitude": edge[1],
    }]
    radius = RadiusSelection(center=center, radius_m=500, geometry="bottom")
    hits = filter_spatial_rows(rows, radius, data_directory=tmp_path)
    assert len(hits) == 1
    assert hits[0]["spatial_distance_m"] == pytest.approx(500)
    radius.geometry = "surface"
    assert not filter_spatial_rows(rows, radius, data_directory=tmp_path)

    corridor = BufferSelection(points=[(-92.02, 27.8), (-91.99, 27.8)], distance_m=1, geometry="bottom")
    assert filter_spatial_rows(rows, corridor, data_directory=tmp_path)
    polygon = PolygonSelection(points=[(-92.000, 27.790), (-91.995, 27.790), (-91.995, 27.810), (-92, 27.810)],
                               geometry="bottom")
    assert not filter_spatial_rows(rows, polygon, data_directory=tmp_path)


def test_nearest_line_interior_and_tied_platforms():
    class Facilities:
        def __init__(self, rows):
            self.rows = rows

        def facility_geometry_version(self):
            return (), ()

        def facility_geometry(self):
            return "EPSG:4326", self.rows

    origin = (-92.0, 27.8)
    pipeline = {
        "segment_number": 10, "company": "BOEM test", "status": "ACT", "product": "OIL",
        "geometry": {"type": "LineString", "coordinates": [(-92.01, 27.81), (-91.99, 27.81)]},
    }
    points = [GEOD.fwd(*origin, angle, 2000)[:2] for angle in (90, 270)]
    facilities = [
        {"complex_id": i, "structure_number": 1, "status": "active",
         "geometry": {"type": "Point", "coordinates": point}}
        for i, point in enumerate(points)
    ]
    result = nearest_facilities(
        Facilities([pipeline]), Facilities(facilities), origin, scope="active",
        pipeline_status=None, pipeline_products=["oil"], pipeline_company="test",
    )
    assert result["pipelines"][0]["point"][0] == pytest.approx(origin[0], abs=1e-7)
    assert result["pipelines"][0]["distance_m"] < 1200
    assert [platform["complex_id"] for platform in result["platforms"]] == [0, 1]


def test_section_chainage_reverses_offset_and_crossing_uses_connected_stations():
    bounds = (-92.02, 27.78, -91.98, 27.82)
    center = (-92.0, 27.8)
    ends = [(-92.01, 27.8), (-91.99, 27.8)]
    line = SectionLine(ends, 500)
    reverse = SectionLine(ends[::-1], 500)
    point = (-92.0, 27.802)
    a, b = line.project_many([point])[0], reverse.project_many([point])[0]
    assert a["distance_m"] + b["distance_m"] == pytest.approx(line.length_m)
    assert a["offset_m"] == pytest.approx(-b["offset_m"])

    longitude, latitude = np.meshgrid([bounds[0], bounds[2]], [bounds[3], bounds[1]])
    plane = TangentPlane(bounds)
    surface = np.full((2, 2), -30.48)
    triangles, sources = terrain_triangles(plane, longitude, latitude, surface, np.full((2, 2), 3))
    start, end = (*center, 0, 0), (*center, 220, 220)
    track = {"msl_rkb_ft": 10, "stations": [start, end]}
    result = survey_seabed(track, plane, triangles, sources)
    crossings = result["crossings"]
    assert len(crossings) == 1
    assert crossings[0]["md_ft"] == pytest.approx(110)
    assert crossings[0]["direction"] == "above_to_below"
    assert [interval["kind"] for interval in result["intervals"]] == ["above", "below"]
    assert result["intervals"][0]["end"]["md_ft"] == pytest.approx(110)
    duplicate = survey_seabed(track | {"stations": [start, (*center, 80, 0), end]}, plane, triangles, sources)
    crossing, = duplicate["crossings"]
    assert (crossing["from_station"], crossing["to_station"]) == (0, 2)
    assert crossing["md_ft"] == pytest.approx(110)
    assert survey_seabed(track | {"stations": [start, (None,) * 4, end]}, plane, triangles, sources)["crossings"] == []
    assert survey_seabed(track | {"msl_rkb_ft": None}, plane, triangles, sources)["intervals"] == []
    assert survey_seabed(track, plane, triangles[:0], sources[:0])["intervals"][0]["kind"] == "unknown"
    surface[0] = np.nan
    assert len(terrain_triangles(plane, longitude, latitude, surface, np.full((2, 2), 3))[0]) == 0


def test_profile_summary_keeps_signed_grade_source_seams_and_midpoint_gaps():
    samples = [
        {"part": part, "distance_m": distance, "elevation_m": height, "source": source, "grade_deg": grade}
        for part, distance, height, source, grade in [
            (0, 0, -8, "boem_west", None), (0, 1, -3, "boem_west", 15),
            (0, 2, -11, "boem_west", -20), (0, 3, None, None, None), (0, 4, None, None, None),
            (0, 5, -12, "gebco", None), (1, 5, -30, "gebco", None),
        ]
    ]
    summary = summarize_profile(samples)
    assert summary["valid_sample_count"] == 5
    assert summary["by_part_source"][0]["high"]["distance_m"] == 1
    assert summary["by_part_source"][0]["steepest"]["grade_deg"] == -20
    assert summary["gaps"] == [{"part": 0, "start_distance_m": 2.5, "end_distance_m": 4.5}]
    assert [item["kind"] for item in summary["breaks"]] == ["source_seam", "part_break"]

    for sample in samples:
        sample["section_elevation_m"] = sample["elevation_m"] if sample["source"] == "gebco" else None
    section = summarize_profile(samples, elevation_field="section_elevation_m")
    assert section["valid_sample_count"] == 2
    assert {row["source"] for row in section["by_part_source"]} == {"gebco"}
    assert section["gaps"] == [{"part": 0, "start_distance_m": 0, "end_distance_m": 4.5}]


def test_track_seabed_strict_excludes_estimated_datum(tmp_path, monkeypatch):
    from spatial.terrain import Bathymetry
    from spatial.wells import SpatialWells

    def elevations(self, longitudes, latitudes, source):
        return np.full(longitudes.shape, -30.48), np.full(longitudes.shape, 3, dtype=np.uint8)

    track = {"msl_rkb_ft": 10, "msl_display_level": "estimated",
             "stations": [(-92.0, 27.8, 0, 0), (-92.0, 27.8, 220, 220)]}
    monkeypatch.setattr(Bathymetry, "grid", elevations)
    monkeypatch.setattr(SpatialWells, "tracks", lambda self, apis: {"tracks": [track], "survey_version": "test"})
    args = ("track-seabed", "608074008700", "--bounds", "-92.02", "27.78", "-91.98", "27.82", "--source", "gebco")
    assert _query(tmp_path, *args)["data"]["crossing"]["md_ft"] == pytest.approx(110)
    strict = _query(tmp_path, *args, "--strict")["data"]
    assert strict["excluded_by_strict_filter"] and not strict["crossings"] and not strict["intervals"]
    track["msl_display_level"] = "strict"
    assert _query(tmp_path, *args, "--strict")["data"]["crossing"]["md_ft"] == pytest.approx(110)
