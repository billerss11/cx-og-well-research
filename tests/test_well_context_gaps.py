from __future__ import annotations

from well_research_config import DATASETS
from well_research_current import well_applications, well_documents, well_timeline_event
from well_research_well_context import (
    COVERAGE_CATEGORIES,
    COVERAGE_DATASETS,
    well_data_coverage,
    well_ownership,
    well_wellbore,
)


API = "177000000001"
OLD_API = "177000000002"
OTHER_API = "177000000003"


def test_permit_owner_applies_to_filing_documents_timeline_and_coverage(tmp_path, write_parquet):
    def filing(number, api, date):
        return dict(SN_APD=number, API_WELL_NUMBER=api, APD_STATUS_DT=date, APD_SUB_STATUS_DT="2020-01-01",
                    REQ_SPUD_DATE=None, BUS_ASC_NAME="Co", PERMIT_TYPE="NEW", RIG_NAME=None, RIG_ID_NUM=None)

    blank = "\t\u00a0"
    write_parquet(tmp_path, DATASETS["apd_main"], [
        filing("P", OLD_API, "2020-01-01"), filing("P", API, "2/1/2020 1:00:00 PM"),
        filing("P", OLD_API, "2020-02-01 13:00:00"),  # same time, later file row
        filing("N", OLD_API, "2020-01-01"), filing("N", None, "2020-02-01"),
        filing(blank, OLD_API, "2020-01-01"), filing(blank, API, "2020-01-02"),
    ])
    write_parquet(tmp_path, DATASETS["application_attachments"], [
        dict(document_id=number, parent_type="APD", parent_id=number, api_well_number=OLD_API,
             document_name="Filing", file_extension="pdf", business_category="Permit", document_date="2020-01-01",
             operator_name="Co", source_family="APD", availability="metadata_only")
        for number in ("P", "N", blank, "orphan")
    ])
    write_parquet(tmp_path, DATASETS["apd_casing_intervals"], [{"SN_APD_FK": "P"}, {"SN_APD_FK": blank}])
    coverage = well_data_coverage(tmp_path, [API, OLD_API])
    for api, expected in ((API, (2, 1, 1)), (OLD_API, (1, 2, 0))):
        counts = coverage[api]["categories"]
        assert (counts["applications"], counts["documents"], counts["casing"]) == expected
        filings = well_applications(tmp_path, api, 10)
        assert filings["records"] == expected[0]
        assert next(r for r in filings["sample"] if r["application_id"] == blank)["document_count"] == 0
        assert well_documents(tmp_path, api, 10)["records"] == expected[1]
    assert well_timeline_event(tmp_path, OLD_API, "APD:P:status")["event"] is None
    detail = well_timeline_event(tmp_path, API, "APD:P:status")
    assert detail["event"]["document_count"] == 1
    sections = {s["key"]: s["rows"] for s in detail["sections"]}
    assert sections["source-record"][0]["source_duplicate_count"] == 3
    assert sections["attachments"][0]["api_well_number"] == API


def test_data_coverage_matches_seven_category_source_joins(
    tmp_path,
    write_parquet,
):
    fixtures = {
        "war_main": [
            {"SN_WAR": "W1", "API_WELL_NUMBER": API},
        ],
        "eor_main": [
            {"SN_EOR": "E1", "API_WELL_NUMBER": API},
        ],
        "eor_completions": [
            {"SN_EOR_FK": "E1", "SN_EOR_WELL_COMP": "C1"},
        ],
        "eor_geomarkers": [
            {"SN_EOR_FK": "E1", "GEO_MARKER_NAME": "M1", "TOP_MD": 100},
        ],
        "eor_perf": [
            {"SN_EOR_WELL_COMP_FK": "C1", "PERF_TOP_MD": 1000},
        ],
        "eor_hydrocarbon_intervals": [
            {"SN_HC_BEARING_INTVL": "I1", "SN_EOR_FK": "E1"},
        ],
        "bhp": [
            {"API_WELL_NUMBER": API, "BHTST_DATE": "2020-01-01"},
        ],
        "open_hole_runs": [
            {"SN_OPEN_HOLE": "O1", "SN_WAR_FK": "W1"},
        ],
        "apd_main": [
            {
                "SN_APD": "A1",
                "API_WELL_NUMBER": OLD_API,
                "APD_STATUS_DT": "2020-01-01",
                "APD_SUB_STATUS_DT": "2020-01-01",
            },
            {
                "SN_APD": "A1",
                "API_WELL_NUMBER": API,
                "APD_STATUS_DT": "2021-01-01",
                "APD_SUB_STATUS_DT": "2021-01-01",
            },
        ],
        "apd_casing_intervals": [
            {"SN_APD_FK": "A1", "SN_APD_CSG_INTV": "CI1"},
        ],
        "war_tubular": [
            {"SN_WAR_FK": "W1", "CASING_SIZE": 9.625},
        ],
        "production": [
            {"Api retirement Date": None, "Api Well Number": OTHER_API},
        ],
        "apm_applications": [
            {"api_well_number": API, "application_id": "M1"},
        ],
        "frs": [
            {"API": API, "DOC_ID": "D1"},
        ],
    }
    for key, rows in fixtures.items():
        write_parquet(tmp_path, DATASETS[key], rows)

    result = well_data_coverage(tmp_path, [API, OLD_API, API])

    assert tuple(result[API]["categories"]) == COVERAGE_CATEGORIES
    assert result[API] == {
        "available_category_count": 5,
        "known_category_count": 6,
        "categories": {
            "regulatory": 1,
            "trajectory": None,
            "wellbore": 7,
            "casing": 2,
            "production": 0,
            "applications": 2,
            "documents": 1,
        },
    }
    assert result[OLD_API]["categories"]["applications"] == 0
    assert result[OLD_API]["categories"]["casing"] == 0
    assert result[OLD_API]["available_category_count"] == 0
    assert set(COVERAGE_DATASETS) == {
        "war_main",
        "azimuth",
        "eor_main",
        "eor_completions",
        "eor_geomarkers",
        "eor_perf",
        "eor_hydrocarbon_intervals",
        "bhp",
        "open_hole_runs",
        "apd_main",
        "apd_casing_intervals",
        "war_tubular",
        "production",
        "apm_applications",
        "frs",
        "application_attachments",
    }


def _write_ownership_sources(tmp_path, write_parquet):
    write_parquet(
        tmp_path,
        DATASETS["boreholes"],
        [
            {
                "API_WELL_NUMBER": API,
                "WELL_NAME": "A",
                "WELL_NAME_SUFFIX": "1",
                "SURF_LEASE_NUMBER": "G1",
                "SURF_AREA_CODE": "AC",
                "SURF_BLOCK_NUMBER": "1",
                "BOTM_LEASE_NUMBER": "G2",
                "BOTM_AREA_CODE": "AC",
                "BOTM_BLOCK_NUMBER": "2",
            }
        ],
    )
    write_parquet(
        tmp_path,
        DATASETS["lease_data"],
        [
            {
                "LEASE_NUMBER": lease,
                "LEASE_STATUS_CODE": "PROD",
                "LEASE_EFFECTIVE_DATE": "2000-01-01",
                "LEASE_EXPIRATION_DATE": None,
                "CURRENT_AREA": 5000,
                "ROYALTY_RATE": 18.75,
            }
            for lease in ("G1", "G2")
        ],
    )
    write_parquet(
        tmp_path,
        DATASETS["company_all"],
        [
            {
                "MMS_COMPANY_NUM": "C1",
                "BUS_ASC_NAME": "Owner Old",
                "MMS_START_DATE": "2000-01-01",
                "MMS_TERM_DATE": "2019-12-31",
            },
            {
                "MMS_COMPANY_NUM": "C1",
                "BUS_ASC_NAME": "Owner Current",
                "MMS_START_DATE": "2020-01-01",
                "MMS_TERM_DATE": None,
            },
            {
                "MMS_COMPANY_NUM": "O1",
                "BUS_ASC_NAME": "Operator One",
                "MMS_START_DATE": "2000-01-01",
                "MMS_TERM_DATE": None,
            },
            {
                "MMS_COMPANY_NUM": "O2",
                "BUS_ASC_NAME": "Operator Two",
                "MMS_START_DATE": "2000-01-01",
                "MMS_TERM_DATE": None,
            },
        ],
    )
    write_parquet(
        tmp_path,
        DATASETS["lease_owner_designated_operator"],
        [
            {
                "LEASE_NUMBER": "G1",
                "MMS_COMPANY_NUM": "C1",
                "ASSIGNMENT_PCT": 100,
                "ASGN_STATUS_CODE": "C",
                "ASGN_APRV_DATE": "2020-01-01",
                "ASGN_EFF_DATE": "2020-02-01",
                "OWNER_GROUP_CODE": "A",
                "LEASE_DESIG_DATE": "2020-03-01",
                "OPERATOR_NUM": operator,
            }
            for operator in ("O1", "O2")
        ],
    )
    history = [
        {
            "LEASE_NUMBER": "G1",
            "MMS_COMPANY_NUM": "C1",
            "ASSIGNMENT_PCT": 100,
            "ASGN_STATUS_CODE": "T",
            "ASGN_APRV_DATE": f"2020-01-{index % 28 + 1:02d}",
            "ASGN_EFF_DATE": f"2020-02-{index % 28 + 1:02d}",
            "ASGN_TERM_DATE": None,
            "OWNER_GROUP_CODE": "A",
            "SN_LSE_OWNER": f"G1-{index:03d}",
        }
        for index in range(105)
    ]
    history.extend(
        {
            "LEASE_NUMBER": "G2",
            "MMS_COMPANY_NUM": "C1",
            "ASSIGNMENT_PCT": 100,
            "ASGN_STATUS_CODE": "T",
            "ASGN_APRV_DATE": f"2021-01-0{index + 1}",
            "ASGN_EFF_DATE": f"2021-02-0{index + 1}",
            "ASGN_TERM_DATE": None,
            "OWNER_GROUP_CODE": "A",
            "SN_LSE_OWNER": f"G2-{index:03d}",
        }
        for index in range(3)
    )
    write_parquet(tmp_path, DATASETS["lease_owner"], history)


def test_ownership_pages_history_per_lease_and_uses_date_aware_bid_name(
    tmp_path,
    write_parquet,
):
    _write_ownership_sources(tmp_path, write_parquet)
    write_parquet(
        tmp_path,
        DATASETS["lease_auction_leases"],
        [
            {
                "LEASE_NUMBER": "G1",
                "SALE_NUMBER": "206",
                "SALE_DATE": "03/17/2010",
                "BROBIDAMOUNT": "$1000000",
                "BROBIDPERUNIT": "200",
                "ROYALTY_RATE": "18.75",
                "INITIAL_AREA": "5000",
                "CURRENT_AREA": "4500",
                "BROSNBID": "B1",
            }
        ],
    )
    write_parquet(
        tmp_path,
        DATASETS["lease_auction_bids"],
        [
            {
                "SN_BID_FK": "B1",
                "MMS_COMPANY_NUM": "C1",
                "BUS_ASC_NAME": name,
                "PERCENTINTEREST": "50%",
                "BPMMSSTARTDATE": "01/01/2010",
                "COMPANIESMMSSTARTDATE": start,
            }
            for name, start in (
                ("Bid Co 2000", "01/01/2000"),
                ("Bid Co 2005", "01/01/2005"),
                ("Bid Co Future", "01/01/2015"),
            )
        ],
    )

    result = well_ownership(tmp_path, API, history_page=3, history_page_size=50)

    assert len(result["lease_summary"]) == 2
    assert len(result["current_owners"]) == 1
    assert result["current_owners"][0]["designated_operator"] == (
        "Operator One; Operator Two"
    )
    assert result["assignment_history_total_counts"] == {"G1": 105, "G2": 3}
    assert len(result["assignment_history"]) == 5
    assert {row["lease_number"] for row in result["assignment_history"]} == {"G1"}
    assert result["auction_context"][0]["company_name"] == "Bid Co 2005"
    assert result["auction_context"][0]["sale_date"] == "2010-03-17T00:00:00"
    assert result["warnings"] == []


def test_ownership_marks_missing_auction_sources_unknown(tmp_path, write_parquet):
    _write_ownership_sources(tmp_path, write_parquet)

    result = well_ownership(tmp_path, API)

    assert result["auction_context"] is None
    assert any("auction" in warning.lower() for warning in result["warnings"])


def _eor_row(api, eor_id):
    return {
        "API_WELL_NUMBER": api,
        "SN_EOR": eor_id,
        "EOR_OPERATION_CD": "DRL",
        "BOREHOLE_STAT_CD": "COM",
        "BOREHOLE_STAT_DT": "2020-01-01",
        "OPERATIONAL_NARRATIVE": "Completed",
        "SUBSEA_COMPLETION_FLAG": "N",
        "SUBSEA_PROTECTION_FLAG": "N",
        "SUBSEA_TREE_HEIGHT_AML": None,
        "OBSTRUCTION_TYPE_CD": None,
        "OBSTRUCTION_HEIGHT_AML": None,
    }


def test_wellbore_returns_all_canonical_joined_records(tmp_path, write_parquet):
    write_parquet(
        tmp_path,
        DATASETS["eor_main"],
        [_eor_row(API, "E1"), _eor_row(OTHER_API, "E2")],
    )
    write_parquet(
        tmp_path,
        DATASETS["eor_completions"],
        [
            {
                "SN_EOR_FK": eor,
                "SN_EOR_WELL_COMP": completion,
                "INTERVAL": "A",
                "COMP_LEASE_NUMBER": "G1",
                "COMP_AREA_CODE": "AC",
                "COMP_BLOCK_NUMBER": "1",
                "COMP_STATUS_CD": "COM",
            }
            for eor, completion in (("E1", "C1"), ("E2", "C2"))
        ],
    )
    markers = [
        {
            "SN_EOR_FK": "E1",
            "GEO_MARKER_NAME": f"Marker {index:03d}",
            "TOP_MD": index * 10,
        }
        for index in range(105)
    ]
    markers.append(
        {"SN_EOR_FK": "E2", "GEO_MARKER_NAME": "Other", "TOP_MD": 1}
    )
    write_parquet(tmp_path, DATASETS["eor_geomarkers"], markers)
    write_parquet(
        tmp_path,
        DATASETS["bhp"],
        [
            {
                "API_WELL_NUMBER": API,
                "FIELD_NAME_CODE": "F",
                "LEASE_NUMBER": "G1",
                "COMPLETION_NAME": "A",
                "RESERVOIR_NAME": "R",
                "BHTST_DATE": "2021-01-01",
                "SI_TIME": 24,
                "BHTST_TEMP": 200,
                "BHTST_SI_PRSS": 1000,
                "BHTST_MD": 9000,
                "BHTST_TVD": 8500,
                "BHTST_PRESSURE": 1100,
                "REMARK": "Stable",
                "REGION_CODE": "GOM",
            }
        ],
    )
    write_parquet(
        tmp_path,
        DATASETS["eor_perf"],
        [
            {
                "SN_EOR_WELL_COMP_FK": completion,
                "PERF_TOP_MD": top,
                "PERF_BASE_MD": top + 100,
                "PERF_TOP_TVD": top - 50,
                "PERF_BOTM_TVD": top + 25,
            }
            for completion, top in (("C1", 8000), ("C2", 7000))
        ],
    )
    write_parquet(
        tmp_path,
        DATASETS["eor_hydrocarbon_intervals"],
        [
            {
                "SN_HC_BEARING_INTVL": interval_id,
                "SN_EOR_FK": eor,
                "INTERVAL_NAME": "Pay",
                "TOP_MD": 7900,
                "BOTTOM_MD": 8200,
                "HYDROCARBON_TYPE_CD": "O",
            }
            for interval_id, eor in (("I1", "E1"), ("I2", "E2"))
        ],
    )
    write_parquet(
        tmp_path,
        DATASETS["eor_hcbearing_completions"],
        [
            {"SN_HC_BEARING_INTVL_FK": "I1", "SN_EOR_WELL_COMP_FK": "C1"},
            {"SN_HC_BEARING_INTVL_FK": "I1", "SN_EOR_WELL_COMP_FK": "C1"},
        ],
    )
    write_parquet(
        tmp_path,
        DATASETS["war_main"],
        [
            {"SN_WAR": "W1", "API_WELL_NUMBER": API},
            {"SN_WAR": "W2", "API_WELL_NUMBER": OTHER_API},
        ],
    )
    write_parquet(
        tmp_path,
        DATASETS["open_hole_runs"],
        [
            {
                "SN_OPEN_HOLE": open_hole_id,
                "SN_WAR_FK": war,
                "BUS_ASC_NAME": "Operator",
                "OPERATIONS_COMPLETED_DATE": "2021-02-01",
                "TOOL_LOGGING_METHOD_NAME": "Wireline",
                "LOG_INTV_TOP_MD": 1000,
                "LOG_INTV_BOTM_MD": 9000,
            }
            for open_hole_id, war in (("O1", "W1"), ("O2", "W2"))
        ],
    )
    write_parquet(
        tmp_path,
        DATASETS["open_hole_tools"],
        [
            {"SN_OPEN_HOLE_FK": "O1", "LOG_TOOL_TYPE_CODE": code}
            for code in ("Z", "A", "A")
        ],
    )

    result = well_wellbore(tmp_path, API)

    assert result["group_counts"] == {
        "eor_records": 1,
        "completions": 1,
        "geological_markers": 105,
        "bhp_surveys": 1,
        "perforations": 1,
        "hydrocarbon_intervals": 1,
        "open_hole_runs": 1,
    }
    assert len(result["geological_markers"]) == 105
    assert result["hydrocarbon_intervals"][0]["interval_id"] == "I1"
    assert result["hydrocarbon_intervals"][0]["linked_completion_count"] == 1
    assert result["open_hole_runs"][0]["tool_codes"] == ["A", "Z"]
    assert result["records"] == 111
    assert result["warnings"] == []
    assert "trajectory" not in result


def test_wellbore_preserves_missing_group_as_unknown(tmp_path, write_parquet):
    write_parquet(tmp_path, DATASETS["eor_main"], [_eor_row(API, "E1")])

    result = well_wellbore(tmp_path, API)

    assert result["eor_records"][0]["eor_id"] == "E1"
    assert result["completions"] is None
    assert result["group_counts"]["completions"] is None
    assert result["warnings"]
