from argparse import ArgumentParser

import pytest

from conftest import DATA_DIR, require_desktop

require_desktop()

from cx_og_research import _envelope
from well_research_spatial import register, run


SURVEY_API = "608044019701"
ORIGIN = (-94.4679, 27.3675)
SECTION = [(-94.475, 27.36725), (-94.46, 27.36725)]


def backend(desktop, action, **body):
    response = desktop.post(f"/api/marine/{action}", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def query(action, *arguments):
    parser = ArgumentParser()
    register(parser.add_subparsers(dest="group"))
    args = parser.parse_args(["spatial", action, *(str(value) for value in arguments)])
    result, code = run(args, DATA_DIR, _envelope)
    assert code == 0
    return result["data"]


def point_args(points):
    return [value for lon, lat in points for value in ("--point", lon, lat)]


@pytest.mark.parametrize("filtered", [False, True])
def test_nearest_facilities(desktop, filtered):
    body, args = {"scope": "active"}, []
    if filtered:
        body = {"scope": "all", "platform_scope": "active", "pipeline_status": "ACT", "pipeline_products": ["OIL"]}
        args = ["--scope", "all", "--platform-scope", "active", "--pipeline-status", "ACT", "--pipeline-product", "OIL"]
    expected = backend(desktop, "nearest", longitude=ORIGIN[0], latitude=ORIGIN[1], **body)
    actual = query("nearest", *ORIGIN, *args)
    assert [actual["origin_longitude"], actual["origin_latitude"]] == expected["origin"]
    for field in ("pipelines", "platforms"):
        assert expected[field]
        for reference, result in zip(expected[field], actual[field], strict=True):
            longitude, latitude = reference.pop("point")
            assert result == {**reference, "longitude": longitude, "latitude": latitude}


@pytest.mark.parametrize("segment", [None, 1])
def test_profiles_and_distance(desktop, segment):
    points = [SECTION[0], (-94.469, 27.37), SECTION[1]]
    if segment is None:
        body, args = {"points": points}, point_args(points)
    else:
        body, args = {"segment_number": segment}, ["--segment", segment]
    expected = backend(desktop, "profile", **body, spacing_m=350, source="auto")
    actual = query("profile", *args, "--spacing-m", 350, "--source", "auto")
    assert any(sample["elevation_m"] is not None for sample in expected["samples"])
    assert actual["samples"] == expected["samples"]
    assert actual["parts"] == [{"distances_m": part["distances_m"]} for part in expected["parts"]]
    assert actual["horizontal_operation"] == expected["horizontal_operation"]
    assert actual["distance_m"] == query("distance", *args)["distance_m"] == expected["distance_m"]


@pytest.mark.parametrize("source,point", [("auto", ORIGIN), ("bluetopo_auto", (-89.1, 28.8))])
def test_point_and_native_grid(desktop, source, point):
    lon, lat = point
    response = desktop.get("/api/marine/point", params={
        "longitude": lon, "latitude": lat, "source": source,
    })
    assert response.status_code == 200, response.text
    expected = response.json()["sample"]
    actual = query("point", *point, "--source", source)["sample"]
    assert expected["elevation_m"] is not None
    assert {field: actual[field] for field in expected} == expected

    bounds = (lon - 0.01, lat - 0.01, lon + 0.01, lat + 0.01)
    expected = backend(desktop, "grid", bounds=bounds, size=15, source=source)
    actual = query("grid", "--bounds", *bounds, "--size", 15, "--source", source)
    assert actual["valid_sample_count"] > 0
    assert [sample["elevation_m"] for sample in actual["samples"]] == expected["elevations"]
    assert [sample["source_code"] for sample in actual["samples"]] == expected["sources"]
    if source == "bluetopo_auto":
        assert set(expected["sources"]) & {4, 5}
        assert expected["msl"]["elevations"] != expected["elevations"]
        assert actual["vdatum_model"] == expected["msl"]["model"]
        assert actual["unconverted"] == expected["msl"]["unconverted"]
        assert [sample["msl_elevation_m"] for sample in actual["samples"]] == expected["msl"]["elevations"]
        assert [sample["msl_source_code"] for sample in actual["samples"]] == expected["msl"]["sources"]


@pytest.mark.parametrize("geometry", ["surface", "bottom", "trajectory"])
def test_spatial_wells(desktop, geometry):
    expected = backend(desktop, "wells", spatial={
        "kind": "radius", "center": ORIGIN, "radius_m": 2_000, "geometry": geometry,
    })
    actual = query("wells", "--center", *ORIGIN, "--radius-m", 2_000, "--geometry", geometry)
    assert expected["total_count"] > 0
    for field in ("total_count", "coverage", "locations", "valid_samples", "msl_count", "survey_version"):
        assert actual[field] == expected[field]
    for reference, result in zip(expected["rows"], actual["rows"], strict=True):
        for key in ("spatial_point", "spatial_origin"):
            lon, lat = reference.pop(key)
            reference[key + "_longitude"], reference[key + "_latitude"] = lon, lat
        assert result == reference


def test_survey_tracks(desktop):
    apis = [SURVEY_API, "608054000500"]
    expected = backend(desktop, "tracks", apis=apis, include_original=True)
    actual = query("tracks", *apis, "--original")
    assert actual["survey_version"] == expected["survey_version"]
    assert len(expected["tracks"]) == len(apis)
    fields = ("longitude", "latitude", "md_ft", "tvd_ft", "reported_longitude", "reported_latitude",
              "deviation_deg", "azimuth_deg")
    for reference, result in zip(expected["tracks"], actual["tracks"], strict=True):
        assert len(reference["stations"]) > 1
        assert reference["msl_rkb_ft"] is not None
        reference["stations"] = [dict(zip(fields, station, strict=True)) for station in reference["stations"]]
        assert result == reference


@pytest.mark.parametrize("points", [SECTION, SECTION[::-1]])
def test_engineering_section(desktop, points):
    expected = backend(desktop, "section", points=points, width_m=650, spacing_m=113)
    actual = query("section", *point_args(points), "--width-m", 650, "--spacing-m", 113)
    assert any(well["api"] == SURVEY_API and well["track"] for well in expected["wells"])
    assert any(well["casing_shoes"] for well in expected["wells"])
    assert expected["platforms"] and expected["pipeline_crossings"]
    assert any(sample["section_elevation_m"] is not None for sample in expected["profile"]["samples"])
    for field in ("distance_m", "spacing_m", "samples"):
        assert actual["profile"][field] == expected["profile"][field]
    for field in ("width_m", "survey_version", "vertical_reference", "wells", "platforms", "pipeline_crossings"):
        assert actual[field] == expected[field]
