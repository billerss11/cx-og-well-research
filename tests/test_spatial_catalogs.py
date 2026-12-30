from argparse import ArgumentParser
from contextlib import closing
import json
import sqlite3
from zipfile import ZipFile

import pandas as pd
import pytest
from shapely.geometry import LineString, box, mapping

from cx_og_research import _envelope, build_parser, run as run_cli
from spatial.geodesic import GEOD
from spatial.geodata import FacilityData
from spatial.seafloor import PUBLICATION as BOEM_PUBLICATION
from spatial.seismic_catalog import PUBLICATION as NAMSS_PUBLICATION, SOURCE_URL
from well_research_core import ResearchDataError
from well_research_spatial import register, run


API = "608174033700"
UNKNOWN_API = "608174033701"


def _query(data_directory, *arguments):
    parser = ArgumentParser()
    register(parser.add_subparsers(dest="group"))
    result, code = run(parser.parse_args(["spatial", *arguments]), data_directory, _envelope)
    assert code == 0
    return result


def _boreholes(data_directory, longitude=-89.995, latitude=28):
    rows = [(API, longitude, latitude), (API, longitude, latitude),
            (UNKNOWN_API, longitude, latitude), (UNKNOWN_API, longitude + 0.1, latitude)]
    table = pd.DataFrame(rows, columns=["API_WELL_NUMBER", "SURF_LONGITUDE_WGS84", "SURF_LATITUDE_WGS84"])
    table["REGION_CODE"] = "G"
    table.attrs["coordinate_version"] = "bsee-horizontal-v1-epsg15856"
    table.to_parquet(data_directory / "df_boreholes.parquet", index=False)


@pytest.fixture
def boem(tmp_path):
    path = tmp_path / BOEM_PUBLICATION
    path.parent.mkdir()
    polygons = {
        1: box(-90.00, 27.98, -89.98, 28.01),
        3: box(-89.99, 27.98, -89.97, 28.01),
        4: box(-89.96, 28.00, -89.95, 28.01),
    }
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript("""
            PRAGMA user_version = 1;
            CREATE TABLE publication (metadata TEXT NOT NULL);
            CREATE TABLE anomalies (id INTEGER PRIMARY KEY, canonical_id INTEGER, properties TEXT, geometry BLOB);
            CREATE VIRTUAL TABLE bounds USING rtree (id, west, east, south, north);
        """)
        connection.execute("INSERT INTO publication VALUES (?)", (json.dumps({
            "source_url": "https://example.org/boem", "source_updated_at": "2026-12-01", "crs": "EPSG:4326",
            "source_count": 4, "unique_count": 3,
        }),))
        properties = json.dumps({"Title": "Test anomaly", "AnomalyType": "Seep-Related",
                                 "WaterBottomAnomalyClass": "High-Positive", "Description": "Test polygon"})
        for oid, polygon in polygons.items():
            west, south, east, north = polygon.bounds
            connection.execute("INSERT INTO bounds VALUES (?, ?, ?, ?, ?)", (oid, west, east, south, north))
            connection.execute("INSERT INTO anomalies VALUES (?, ?, ?, ?)", (oid, oid, properties, polygon.wkb))
        connection.execute("INSERT INTO anomalies VALUES (2, 1, ?, NULL)", (properties,))
    return tmp_path


def test_boem_bounds_proximity_and_unique_route_overlap(boem, monkeypatch):
    _boreholes(boem)
    bounded = _query(boem, "seafloor", "--bounds", "-90.001", "28", "-89.995", "28.02")
    row, = bounded["data"]["rows"]
    assert row["source_object_ids"] == [1, 2]
    assert -90.001 < row["longitude"] < -89.995
    assert bounded["coverage"][0]["record_count"] == 3
    assert "geometry" not in row

    near = _query(boem, "seafloor", "--api", API)["data"]
    assert near["horizontal_operation"] == "EPSG:15856"
    assert near["radius_m"] == 1_000
    assert near["rows"][0]["distance_m"] == 0
    assert near["rows"][1]["distance_m"] == pytest.approx(492, abs=2)
    with pytest.raises(ResearchDataError, match="one usable published WGS84 surface position"):
        _query(boem, "seafloor", "--api", UNKNOWN_API)

    route = [(-90.01, 28), (-89.96, 28)]
    monkeypatch.setattr(FacilityData, "profile_lines", lambda _, segment: ([route, route[::-1]], "EPSG:15851"))
    overlap = _query(boem, "seafloor", "--segment", "11491")["data"]
    assert {row["object_id"] for row in overlap["rows"]} == {1, 3, 4}
    assert overlap["rows"][-1]["relation"] == "touch"
    assert overlap["unique_overlap_m"] == pytest.approx(GEOD.inv(-90.00, 28, -89.97, 28)[2], abs=0.01)
    assert sum(row["overlap_m"] for row in overlap["rows"]) > overlap["unique_overlap_m"]


def test_boem_reports_unavailable_publication(tmp_path):
    args = ("seafloor", "--bounds", "-90.001", "28", "-89.995", "28.02")
    with pytest.raises(ResearchDataError, match="publication is missing"):
        _query(tmp_path, *args)
    path = tmp_path / BOEM_PUBLICATION
    assert not path.exists()
    path.parent.mkdir()
    path.write_bytes(b"invalid SQLite file")
    with pytest.raises(ResearchDataError, match="publication is unreadable"):
        _query(tmp_path, *args)


@pytest.fixture
def namss(tmp_path):
    path = tmp_path / NAMSS_PUBLICATION
    path.parent.mkdir(parents=True)
    surveys, features = [], []
    home = SOURCE_URL.removesuffix("/search/")
    for survey_id, dimension, kind, shape in (
        ("volume", "3D", "footprint", box(-92, 27, -91, 28)),
        ("line", "2D", "trackline", LineString([(-92, 27.58), (-91, 27.58)])),
        ("east", "3D", "footprint", box(-91.2, 27, -91, 28)),
    ):
        surveys.append({"survey_id": survey_id, "title": survey_id, "dimension": dimension,
                        "coverage_kind": kind, "source_url": f"{home}/survey/{survey_id}/",
                        "download_url": f"{home}/data/{survey_id}.zip" if survey_id == "volume" else None})
        features.append({"properties": {"survey_id": survey_id, "coverage_kind": kind}, "geometry": mapping(shape)})
    path.write_text(json.dumps({"version": 1, "source_url": SOURCE_URL, "refreshed_at": "2026-12-29",
                                "surveys": surveys, "coverage": {"features": features}}), encoding="utf-8")
    return tmp_path


def test_namss_coverage_status_distance_and_well_matches(namss, monkeypatch):
    archives = namss / "seismic" / "archives"
    archives.mkdir()
    with ZipFile(archives / "volume.zip", "w") as archive:
        archive.writestr("file.sgy", b"placeholder")
    catalog = _query(namss, "seismic-catalog")["data"]
    assert catalog["coverage_counts"] == {"footprint": 2, "trackline": 1}
    assert [row["local_status"] for row in catalog["surveys"]] == ["downloaded", "unknown", "unknown"]
    assert all("geometry" not in row for row in catalog["surveys"])

    (archives / "volume.zip.aria2").touch()
    args = ("seismic-nearby", "-91.4", "27.5", "--radius-km", "25")
    footprint, line, near = _query(namss, *args)["data"]["surveys"]
    assert footprint["relationship"] == "inside_footprint"
    assert footprint["distance_km"] == 0
    assert footprint["local_status"] == "missing"
    assert line["relationship"] == "near_trackline"
    assert line["distance_km"] == pytest.approx(8.87, abs=0.03)
    assert near["relationship"] == "near_footprint"
    assert near["distance_km"] == pytest.approx(19.76, abs=0.05)

    monkeypatch.setattr("spatial.seismic_catalog.local_volumes", lambda _: [{"survey_id": "volume"}])
    assert _query(namss, *args)["data"]["surveys"][0]["local_status"] == "ready"
    _boreholes(namss, -91.4, 27.5)
    wells = _query(namss, "seismic-nearby", "--api", API, "--api", UNKNOWN_API, "--radius-km", "5")["data"]
    assert [point["match_count"] for point in wells["points"]] == [1, None]
    assert wells["matches"] == [{"api": API, "survey_id": "volume", "distance_km": 0,
                                  "relationship": "inside_footprint"}]
    selection = namss / "selection.json"
    selection.write_text(json.dumps([API, UNKNOWN_API]), encoding="utf-8")
    args = build_parser().parse_args([
        "--data-dir", str(namss), "--selection", str(selection), "spatial", "seismic-nearby", "--radius-km", "5",
    ])
    result, code = run_cli(args)
    assert code == 0 and result["data"] == wells


def test_missing_and_corrupt_namss_are_distinct_from_no_matches(tmp_path, namss):
    empty = _query(namss, "seismic-nearby", "-80", "25")
    assert empty["data"]["surveys"] == [] and empty["data"]["status"] == "available"
    path = tmp_path / NAMSS_PUBLICATION
    path.write_text("invalid JSON", encoding="utf-8")
    assert _query(namss, "seismic-catalog")["coverage"][0]["status"] == "unavailable"
    path.unlink()
    assert _query(namss, "seismic-catalog")["coverage"][0]["status"] == "missing"
