from __future__ import annotations

import pytest

from conftest import DATA_DIR, require_desktop

require_desktop()

from cx_og_research import build_parser, run
from well_research_core import to_jsonable


PRODUCING_API = "608054000500"
COST_API = "177194038602"


def query(*tokens):
    args = build_parser().parse_args(["--data-dir", str(DATA_DIR), *map(str, tokens)])
    result, status = run(args)
    assert status == 0, result
    return to_jsonable(result["data"])


def post(desktop, route, **body):
    response = desktop.post(f"/api/marine/{route}", json=body)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(("topic", "period", "cumulative"), [
    ("production", "2021-10", False),
    ("production", "2021", False),
    ("production", "2021-10", True),
    ("platforms", "2021", False),
])
def test_history_rows_and_aggregates_match_desktop(desktop, topic, period, cumulative):
    bounds = [-96, 26, -87, 30]
    expected = post(desktop, "history", topic=topic, period=period, bounds=bounds, cumulative=cumulative)
    actual = query("history", "cumulative" if cumulative else "period", topic, period,
                   "--bounds", *bounds, "--page-size", 75000)
    assert expected["points"]
    assert actual["total_count"] == len(expected["points"]) == expected["summary"]["point_count"]
    for key in ("window", "coverage"):
        assert actual[key] == expected[key], key
    for key in ("oil_bbl", "gas_mcf", "water_bbl", "reporting_months", "reported_periods"):
        assert actual["summary"][key] == expected["summary"][key], key
    assert actual["rows"] == expected["points"]
    if topic == "platforms":
        for event in ("platform_installation", "platform_removal"):
            assert actual["summary"][event] == sum(point["event"] == event for point in expected["points"])


@pytest.mark.parametrize(("cutoff", "scenario"), [
    ("2020-07", "p50"),
    ("2021-10", "p50"),
    ("2021-10", "p90"),
])
def test_indicators_and_cutoff_evidence_match_desktop(desktop, cutoff, scenario):
    options = dict(metric="abandonment_cost_usd", cutoff_month=cutoff, scenario=scenario)
    expected = post(desktop, "wells", apis=[PRODUCING_API, COST_API], analysis=options)
    tokens = ("--cutoff-month", cutoff, "--scenario", scenario, "--metric", options["metric"])
    actual = query("wells", "indicators", "--api", PRODUCING_API, "--api", COST_API, *tokens)
    assert actual["total_count"] == len(expected["rows"]) == 2
    for key in ("cutoff_month", "latest_month", "abandonment_cost_scenario", "comparison",
                "population", "matching", "known", "unknown", "bins"):
        assert actual[key] == expected["analysis"][key], key
    for record, reference in zip(actual["rows"], expected["rows"], strict=True):
        assert record["api"] == reference["api"]
        assert record["metric_value"] == reference["metric_value"]
        assert record["metric_class"] == reference["metric_class"]
        assert record["engineering"] == reference["engineering"]

    evidence = post(desktop, "wells/evidence", api=COST_API, cutoff_month=cutoff,
                    scenario=scenario, version=expected["analysis"]["version"])
    cost = next(row for row in evidence["rows"] if row["kind"] == "abandonment_cost")
    assert cost["as_of_applicable"] is (cutoff >= "2020-08")
    actual_cost = next(record["metric_value"] for record in actual["rows"] if record["api"] == COST_API)
    assert actual_cost == (cost[scenario] if cost["as_of_applicable"] else None)
    evidence_rows = query("wells", "indicator-evidence", "--api", COST_API, *tokens, "--page-size", 100)
    assert evidence_rows["total_count"] == len(evidence["rows"])
    assert evidence_rows["rows"] == evidence["rows"]


def test_dashboard_aggregates_match_desktop(desktop):
    response = desktop.get("/api/dashboard")
    assert response.status_code == 200, response.text
    expected = response.json()["data"]
    actual = query("dashboard")
    for dashboard in (actual, expected):
        dashboard["snapshot"].pop("generated_at")
        decom = dashboard["decommissioning"]
        decom["obligations"].sort(key=lambda row: (row["asset_type"], row["status"]))
        decom["cost_ranges"].sort(key=lambda row: row["asset_type"])
    for section, payload in expected.items():
        assert actual[section] == payload, section
