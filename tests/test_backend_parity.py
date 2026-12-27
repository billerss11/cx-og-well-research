from __future__ import annotations

import duckdb
import pytest

from conftest import DATA_DIR, require_desktop

require_desktop()

from backend.repositories.approvals import ApprovalsRepository
from backend.repositories.decommissioning import DecommissioningRepository
from backend.repositories.field_lease_context import FieldLeaseContextRepository
from backend.repositories.pipelines import PipelineRepository
from backend.repositories.platforms import PlatformRepository
from backend.repositories.wells import WellRepository

from cx_og_research import build_parser, run
from well_research_core import to_jsonable
from well_research_current import (
    build_dossier,
    evidence_detail,
    pipeline_detail,
    platform_detail,
    production_comparison,
    search_approvals,
    search_evidence,
    search_pipelines,
    search_platforms,
    search_wells,
    well_applications,
    well_documents,
    well_timeline,
)
from well_research_decom_queries import authority_detail
from well_research_queries import (
    casing_analysis,
    casing_versions,
    lease_activity,
    well_files_page,
    well_filter_options,
    well_permits_page,
    well_suggestions,
    well_summary,
)


REGULATORY_API = "608044019701"
PRODUCTION_API = "608054000500"


def normalized(value):
    return to_jsonable(value)


def coverage_counts(rows):
    return {
        str(row["source"]): int(row["record_count"])
        for row in rows
        if row.get("record_count") is not None
    }


def test_new_standalone_well_queries_match_backend():
    backend = WellRepository(DATA_DIR)
    assert normalized(well_suggestions(DATA_DIR, "MADISON", 10)) == normalized(
        backend.well_search_suggestions("MADISON", 10)
    )
    assert normalized(well_filter_options(DATA_DIR, "field", "MAD", 5)) == normalized(
        backend.filter_options("field", "MAD", 5)
    )
    # The CLI adds the published subsea depth and an explicit correction list.
    expected = backend.summary(PRODUCTION_API)
    expected["subsea_td_ft"] = duckdb.execute(
        "SELECT WELL_TD_SS FROM read_parquet(?) WHERE API_WELL_NUMBER = ?",
        [str(DATA_DIR / "df_boreholes.parquet"), PRODUCTION_API],
    ).fetchone()[0]
    expected["corrections"] = []
    assert normalized(well_summary(DATA_DIR, PRODUCTION_API)) == normalized(expected)
    assert normalized(casing_versions(DATA_DIR, PRODUCTION_API)) == normalized(
        backend.casing_versions(PRODUCTION_API)
    )
    assert normalized(
        lease_activity(DATA_DIR, PRODUCTION_API, "G10379", 1, 5, False)
    ) == normalized(
        backend.lease_activity(PRODUCTION_API, "G10379", 1, 5, False)
    )
    permit_rows, permit_total = backend.permits(REGULATORY_API, 1, 10)
    permit_page = well_permits_page(DATA_DIR, REGULATORY_API, 1, 10)
    assert permit_page["total_count"] == permit_total
    assert normalized(permit_page["rows"]) == normalized(permit_rows)
    file_rows, file_total = backend.files(REGULATORY_API, 1, 10)
    file_page = well_files_page(DATA_DIR, REGULATORY_API, 1, 10)
    assert file_page["total_count"] == file_total
    assert normalized(file_page["rows"]) == normalized(file_rows)


@pytest.mark.parametrize("api,source,units", [
    (PRODUCTION_API, "war", "feet"),
    ("608114079600", "war", "meters"),
    ("608114079600", "apd", "feet"),
])
def test_casing_pressures_and_depths_match_desktop(api, source, units):
    expected = WellRepository(DATA_DIR).casing_analysis(api, source, 1, units)
    assert expected and expected["rows"]
    if source == "war":
        # The desktop aliases liner and shoe test pressures to APD strength
        # fields. Compare every value using the original WAR field meanings.
        for row in expected["rows"]:
            row["liner_test_pressure_psi"] = row.pop("burst_psi")
            row["shoe_test_pressure_psi"] = row.pop("collapse_psi")
    assert normalized(casing_analysis(DATA_DIR, api, source, 1, units)) == normalized(expected)


def test_manual_depth_correction_matches_backend_and_source():
    api = "608114035501"
    reference = WellRepository(DATA_DIR).summary(api)
    skill = well_summary(DATA_DIR, api)
    change, = skill["corrections"]
    rig = reference.pop("rkb_correction")
    patch, = reference.pop("well_patches")
    assert change["id"] == rig["id"] == patch["id"]
    assert change["evidence"] == rig["evidence"] == patch["evidence"]
    assert change["reason"] == rig["reason"] == patch["reason"]
    assert change["changes"]["RKB_ELEVATION"] == {
        "reported": rig["reported_ft"], "effective": rig["effective_ft"],
    }
    before, after = patch["changes"]["WELL_TD_SS"]
    assert change["changes"]["WELL_TD_SS"] == {"reported": before, "effective": after}
    assert skill["subsea_td_ft"] == after
    assert normalized({key: skill[key] for key in reference}) == normalized(reference)


@pytest.mark.parametrize("lease", ["00008", "G05800"])
def test_standalone_decommissioning_authority_detail_matches_backend(lease):
    expected = DecommissioningRepository(DATA_DIR).authority_detail("LSE", lease)
    for row in expected["inventory"]:
        # The desktop totals the eight obligations in AuthorityDetailPanel.vue.
        assert len(row["obligations"]) == 8
        row["obligation_count"] = sum(row["obligations"].values())
    assert normalized(authority_detail(DATA_DIR, "LSE", lease)) == normalized(expected)


def test_field_lease_relationship_counts_and_areas():
    raw = DATA_DIR / "unzipped"
    fields = ["WD030", "GC654"]
    desktop = FieldLeaseContextRepository(
        raw / "appendadelimit" / "appendadelimit.txt", raw / "ActiveLeasePolygons.gdb",
        raw / "BlockPolygons.gdb", DATA_DIR / "df_boreholes.parquet",
    ).query(fields)
    result, status = run(build_parser().parse_args(
        ["--data-dir", str(DATA_DIR), "fields", "lease-context", *fields]
    ))
    assert status == 0
    actual = result["data"]
    for key, value in desktop["counts"].items():
        if key == "unmapped_relationships":
            key = "missing_relationships"
        assert actual["counts"][key] == value
    assert actual["counts"]["unknown_relationships"] == 0
    expected = {f["properties"]["lease_number"]: f["properties"] for f in desktop["active_leases"]["features"]}
    assert expected.keys() == {row["lease_number"] for row in actual["active_leases"]}
    for row in actual["active_leases"]:
        other = expected[row["lease_number"]]
        for key in ("current_area", "field_codes", "status"):
            assert row[key] == other[key]
        for key in ("effective_date", "expiration_date"):
            assert (row[key] or "")[:10] == (other[key] or "")[:10]
    assert {(row["area_code"], row["block_number"]) for row in actual["fallback_blocks"]} == {
        (item["properties"]["area_code"], item["properties"]["block_number"])
        for item in desktop["fallback_blocks"]["features"]
    }


def test_exact_and_fuzzy_well_search_match_backend():
    backend = WellRepository(DATA_DIR)
    cases = [
        ("608054000500", "exact", 90, True),
        ("MADSN", "fuzzy", 70, True),
    ]
    for query, match_mode, threshold, partial in cases:
        backend_rows, backend_total, _batch = backend.search(
            [query],
            1,
            10,
            "api_well_number",
            "asc",
            match_mode,
            threshold,
            partial,
        )
        skill = search_wells(
            DATA_DIR,
            query,
            page=1,
            page_size=10,
            sort_by="api_well_number",
            sort_direction="asc",
            match_mode=match_mode,
            threshold=threshold,
            partial=partial,
        )
        assert skill["total_count"] == backend_total
        assert normalized(skill["rows"]) == normalized(backend_rows)


def test_exact_and_fuzzy_evidence_search_match_backend():
    backend = WellRepository(DATA_DIR)
    cases = [
        ("stuck pipe", "exact", 90, True),
        ("stuck ppe", "fuzzy", 75, True),
    ]
    for query, match_mode, threshold, partial in cases:
        backend_result = backend.search_evidence(
            [query],
            1,
            10,
            match_mode,
            threshold,
            partial,
            "matches",
        )
        skill = search_evidence(
            DATA_DIR,
            query,
            page=1,
            page_size=10,
            match_mode=match_mode,
            threshold=threshold,
            partial=partial,
            sort_by="matches",
        )
        assert normalized(skill) == normalized(backend_result)


def test_evidence_details_match_desktop_beyond_final_page():
    api = "608114061100"
    terms = ["stuck pipe"]
    desk = WellRepository(DATA_DIR).search_evidence_detail(terms, api, 99, 99, 2, "exact", 90, True)
    skill = evidence_detail(DATA_DIR, terms[0], api, war_page=99, attachment_page=99, page_size=2)
    assert normalized(skill) == normalized(desk)


def test_metadata_only_and_multi_api_search():
    backend = WellRepository(DATA_DIR)
    for terms in (["stuck pipe"], ["Auger", "MC807"], [PRODUCTION_API, REGULATORY_API, "999999999999"]):
        rows, total, batch = backend.search(terms, 1, 10, "api_well_number", "asc", "exact", 90, True)
        result = search_wells(DATA_DIR, "\n".join(terms), page_size=10)
        assert result["total_count"] == total
        assert normalized(result["rows"]) == normalized(rows)
        assert result.get("exact_api_batch") == batch


def test_apm_fields_and_rig_register_do_not_change_filing_count():
    desktop = WellRepository(DATA_DIR)
    rows, count, _, _ = desktop.applications(REGULATORY_API, source="APM", page=1, page_size=100)
    args = build_parser().parse_args(["--data-dir", str(DATA_DIR), "well", "applications",
                                      REGULATORY_API, "--source", "APM", "--page-size", "100"])
    result, status = run(args)
    assert status == 0
    data = result["data"]
    assert data["total_count"] == count
    assert data["rows"] == normalized(rows)
    assert any(r["operation_description"] for r in rows)
    # Compare numeric IDs to the published register independently. The desktop
    # currently joins differently formatted VARCHARs and leaves this row blank.
    source = next(r for r in rows if r["rig_id"] is not None)
    rig = data["rig_register"][source["rig_id"]]
    expected = duckdb.execute("""
        SELECT RIG_ID_NUM, RIG_NAME, RIG_TYPE_CODE, ABS_CERT_EXPR_DT, CG_CERT_EXPR_DT
        FROM read_parquet(?) WHERE RIG_ID_NUM = ?::DOUBLE
    """, [str(DATA_DIR / "df_apm_rig_view.parquet"), source["rig_id"]]).fetchall()
    assert len(expected) == 1
    fields = ("register_id", "rig_name", "rig_type_code", "abs_certificate_expiration",
              "coast_guard_certificate_expiration")
    assert normalized([rig[key] for key in fields]) == normalized(list(expected[0]))


def test_production_comparison_matches_backend_stream():
    backend = WellRepository(DATA_DIR).production(PRODUCTION_API)
    skill = production_comparison(DATA_DIR, [PRODUCTION_API], "well")
    assert skill["totals"]["series_count"] == 1
    assert not skill["series"][0]["truncated"]
    assert normalized(skill["series"][0]["summary"]) == normalized(backend["summary"])
    assert normalized(skill["series"][0]["rows"]) == normalized(backend["rows"])


def test_applications_documents_and_timeline_match_backend():
    backend = WellRepository(DATA_DIR)

    app_rows, app_total, app_coverage, app_warnings = backend.applications(
        REGULATORY_API, page=1, page_size=10
    )
    skill_apps = well_applications(DATA_DIR, REGULATORY_API, 10)
    assert skill_apps["records"] == app_total
    assert normalized(skill_apps["sample"]) == normalized(app_rows)
    assert skill_apps["warnings"] == app_warnings
    assert sum(coverage_counts(app_coverage).values()) == app_total

    document_rows, document_total, document_coverage, document_warnings = (
        backend.documents(REGULATORY_API, page=1, page_size=10)
    )
    skill_documents = well_documents(DATA_DIR, REGULATORY_API, 10)
    comparable_fields = (
        "document_id",
        "parent_type",
        "parent_id",
        "api_well_number",
        "document_name",
        "file_extension",
        "business_category",
        "document_date",
        "operator_name",
        "source_family",
        "file_size_source",
        "lease_number",
        "area",
        "block",
    )
    assert skill_documents["records"] == document_total
    assert [
        {field: normalized(row.get(field)) for field in comparable_fields}
        for row in skill_documents["sample"]
    ] == [
        {field: normalized(row.get(field)) for field in comparable_fields}
        for row in document_rows
    ]
    assert skill_documents["warnings"] == document_warnings
    assert sum(coverage_counts(document_coverage).values()) == document_total
    assert all("local_path" not in row for row in skill_documents["sample"])

    timeline_rows, timeline_total, timeline_coverage, timeline_warnings = (
        backend.timeline(REGULATORY_API, page=1, page_size=10)
    )
    skill_timeline = well_timeline(DATA_DIR, REGULATORY_API, None, 10)
    assert skill_timeline["records"] == timeline_total
    assert normalized(skill_timeline["sample"]) == normalized(timeline_rows)
    assert skill_timeline["warnings"] == timeline_warnings
    backend_source_counts = {
        source: count
        for source, count in coverage_counts(timeline_coverage).items()
        if count
    }
    assert skill_timeline["source_counts"] == backend_source_counts


def test_known_dossier_section_counts_match_backend():
    backend = WellRepository(DATA_DIR)
    _, application_total, _, _ = backend.applications(
        PRODUCTION_API, page=1, page_size=1
    )
    _, document_total, _, _ = backend.documents(
        PRODUCTION_API, page=1, page_size=1
    )
    _, timeline_total, _, _ = backend.timeline(
        PRODUCTION_API, page=1, page_size=1
    )
    production = backend.production(PRODUCTION_API)
    dossier = build_dossier(
        DATA_DIR,
        PRODUCTION_API,
        1,
        sections=["production", "applications", "documents", "timeline"],
    )
    assert dossier["identity"]["API_WELL_NUMBER"] == PRODUCTION_API
    assert dossier["availability"]["production"] == len(production["rows"])
    assert dossier["availability"]["applications"] == application_total
    assert dossier["availability"]["documents"] == document_total
    assert dossier["availability"]["timeline"] == timeline_total


@pytest.mark.parametrize("asset_type", ["well", "unresolved", "pipeline"])
def test_approval_filtering_matches_backend(asset_type):
    backend = ApprovalsRepository(DATA_DIR).query(
        page=1,
        page_size=10,
        asset_type=asset_type,
    )
    skill = search_approvals(
        DATA_DIR,
        page=1,
        page_size=10,
        asset_type=asset_type,
    )
    assert skill["total_count"] == backend["total_count"]
    assert skill["matching_asset_count"] == backend["matching_asset_count"]
    assert normalized(skill["rows"]) == normalized(backend["rows"])


def test_platform_attributes_and_detail_match_backend_without_geometry():
    backend_repository = PlatformRepository(
        DATA_DIR / "unzipped" / "Platforms.gdb",
        DATA_DIR,
    )
    backend_query = backend_repository.query()
    backend_rows = [
        feature["properties"]
        for feature in backend_query["geojson"]["features"][:25]
    ]
    skill_query = search_platforms(DATA_DIR, page=1, page_size=25)
    assert skill_query["total_count"] == backend_query["summary"]["total_platforms"]
    for backend_row, skill_row in zip(backend_rows, skill_query["rows"]):
        assert {
            key: normalized(skill_row.get(key))
            for key in backend_row
        } == normalized(backend_row)

    backend_detail = backend_repository.detail(822, 1)
    skill_detail = platform_detail(DATA_DIR, 822, 1, 10)
    safe_fields = (
        "complex_id",
        "structure_number",
        "structure_name",
        "install_date",
        "removal_date",
    )
    assert {
        field: normalized(backend_detail["platform"].get(field))
        for field in safe_fields
    } == {
        field: normalized(skill_detail["source_attributes"].get(field))
        for field in safe_fields
    }
    assert len(skill_detail["removal_history"]) == len(
        backend_detail["removal_history"]
    )
    assert len(skill_detail["approvals"]) == len(
        backend_detail["approval_history"]
    )


def test_pipeline_attributes_filters_and_detail_match_backend_without_geometry():
    backend_repository = PipelineRepository(
        DATA_DIR / "unzipped" / "Pipelines.gdb",
        data_directory=DATA_DIR,
    )
    backend_query = backend_repository.query(
        status="ACT",
        product="OIL",
        company="RENAISSANCE",
    )
    backend_rows = [
        feature["properties"]
        for feature in backend_query["geojson"]["features"][:25]
    ]
    skill_query = search_pipelines(
        DATA_DIR,
        status="ACT",
        product="OIL",
        company="RENAISSANCE",
        page=1,
        page_size=25,
    )
    assert skill_query["total_count"] == backend_query["summary"]["matched_segments"]
    assert normalized(skill_query["rows"]) == normalized(backend_rows)

    backend_detail, backend_coverage, backend_warnings = backend_repository.detail(
        "1",
        history_page=1,
        history_page_size=10,
    )
    skill_detail = pipeline_detail(
        DATA_DIR,
        "1",
        history_page=1,
        history_page_size=10,
        sample_limit=10,
    )
    assert normalized(skill_detail["source_attributes"]) == normalized(
        backend_detail["map_segment"]
    )
    assert skill_detail["permit_history"]["total_count"] == len(
        backend_detail["permit_records"]
    )
    assert "cathodic_code" in skill_detail["segment"]
    assert normalized(skill_detail["segment"]["cathodic_code"]) == normalized(
        backend_detail["permit_overview"]["cathodic_code"]
    )
    assert len(skill_detail["submittals"]) == backend_detail["history"]["total_count"]
    assert normalized(
        [str(row["segment_number"]) for row in skill_detail["connections"]]
    ) == normalized(backend_detail["connected_segment_numbers"])
    assert len(skill_detail["approvals"]) == len(backend_detail["approvals"])
    assert set(backend_warnings).issubset(skill_detail["warnings"])
    assert any(
        "differs from latest permit status" in warning
        for warning in skill_detail["warnings"]
    )
    assert coverage_counts(backend_coverage)["Pipeline permits"] == len(
        backend_detail["permit_records"]
    )
