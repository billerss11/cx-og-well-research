import pytest

from well_research_gulf_spatial import summarize


def rows(values, positions=None):
    if positions is None:
        positions = [(-90, 27)] * len(values)
    return [{"longitude": lon, "latitude": lat, "metric_value": value, "id": str(index)}
            for index, ((lon, lat), value) in enumerate(zip(positions, values, strict=True))]


def aggregate(records, **options):
    defaults = dict(metric="abandonment_cost_usd", unit="USD", statistic="sum", km=10,
                    scale="quantile", minimum_known=1, page=1, page_size=10)
    return summarize(records, **{**defaults, **options})


@pytest.mark.parametrize(("km", "expected"), [(5, "C-141R-19"), (10, "C-71R-10"), (25, "C-29R-4")])
def test_equal_area_cells_match_desktop_reference(km, expected):
    points = rows([1, 2], [(-90, 27), (-97, 26)])
    grid = aggregate(points, km=km)["grid"]
    assert [record["grid_cell_id"] for record in points] == ["C0R0", expected]
    assert [cell["id"] for cell in grid["cells"]] == [expected, "C0R0"]
    assert grid["cell_area_km2"] == km ** 2


def test_lower_grid_edges_are_included():
    grid = aggregate(rows([1, 2], [(-90.20102241753257, 26.7291029520803),
                                   (-90.1005907454379, 26.819462471485203)]))["grid"]
    assert [cell["id"] for cell in grid["cells"]] == ["C-2R-3", "C-1R-2"]


def test_grid_keeps_unknown_and_zero_and_counts_colocated_records():
    records = rows([12, 8, None, None, 0], [(-90, 27)] * 3 + [(-89, 27), (-88, 27)])
    grid = aggregate(records)["grid"]
    assert [(cell["records"], cell["known"], cell["value"], cell["band"]) for cell in grid["cells"]] == [
        (3, 2, 20, 1), (1, 0, None, None), (1, 1, 0, 0),
    ]
    restricted = aggregate(records, minimum_known=2, page_size=1)["grid"]
    assert restricted["excluded_cells"] == 2 and restricted["records"] == 5
    assert restricted["cells"][0]["value"] == 20
    counts = aggregate(records, statistic="count", page_size=1)["grid"]
    assert counts["cell_count"] == 3 and counts["cells"][0]["value"] == 3


def test_grid_excludes_unanswered_and_incompatible_measurements_from_statistics():
    grid = aggregate(rows(["yes", "yes", "no", "conflict", None]), metric="h2s_latest_response",
                     statistic="percent")["grid"]
    assert grid["cells"][0]["known"] == 3
    assert grid["cells"][0]["value"] == pytest.approx(200 / 3)
    assert grid["unit"] == "%"
    measured = aggregate(rows([1, -7, 0, 2, None, float("nan"), float("inf")]), metric="temperature_f",
                         statistic="median")["grid"]
    assert measured["cells"][0]["value"] == 0.5
    assert measured["cells"][0]["known"] == 4


def test_heatmap_references_count_and_volume_without_paging_the_statistics():
    records = rows([0, -2, None, 3, 6])
    records[3].update(longitude=-85, latitude=29)
    heatmap = aggregate(records, km=None, metric="oil_bbl", unit="bbl", volume_scale=12, page_size=1)["heatmap"]
    assert heatmap["reference"] == 960000 and heatmap["weight_count"] == 2
    assert heatmap["weights"] == [{"id": "3", "value": 3, "weight": 3 / 960000, "longitude": -85, "latitude": 29}]
    assert heatmap["total_weight"] == pytest.approx(9 / 960000)
    static = aggregate(records, km=None)["heatmap"]
    assert static["reference"] == 6 and static["total_weight"] == 1.5
    counts = aggregate(records, km=None, statistic="count", metric="records")["heatmap"]
    assert counts["reference"] is None and counts["total_weight"] == counts["records"] == 5
