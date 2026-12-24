from __future__ import annotations

from pathlib import Path

from well_research_current import (
    coverage,
    pipeline_detail,
    platform_detail,
    search_pipelines,
    search_platforms,
    well_documents_page,
)
from well_research_flow import flow_context


def _structure(
    complex_id: int,
    structure_number: int,
    lease: str,
    area: str,
    block: str,
    name: str,
) -> dict:
    return {
        "COMPLEX_ID_NUM": complex_id,
        "STRUCTURE_NUMBER": structure_number,
        "LEASE_NUMBER": lease,
        "AREA_CODE": area,
        "BLOCK_NUMBER": block,
        "STRUCTURE_NAME": name,
    }


def _permit(segment: str, product: str, lease: str = "G00001") -> dict:
    return {
        "segment_number": segment,
        "origin_name": "A",
        "origin_area_code": "MC",
        "origin_block_number": "1",
        "origin_lease_number": lease,
        "destination_name": "B",
        "destination_area_code": "MC",
        "destination_block_number": "2",
        "destination_lease_number": None,
        "origin_endpoint_key": "MC|1|A",
        "destination_endpoint_key": "MC|2|B",
        "approved_date": "2025-01-01",
        "status_code": "ACT",
        "product_code": product,
        "operator_number": "001",
        "operator_name": "Operator",
        "max_water_depth_ft": 100,
        "maop_psi": 900,
        "segment_length_ft": 1000,
        "authority_code": "ROW",
        "abandonment_date": None,
        "out_of_service_date": None,
        "source_row_number": 1,
    }


def _write_flow_files(data_dir: Path, write_parquet) -> None:
    write_parquet(
        data_dir,
        "df_mcp_flow_lease_units.parquet",
        [
            {
                "lease_unit_number": "G00001",
                "measurement_location_id": "M1",
                "commingling_system_number": "S1",
                "commingling_status_code": "APPROVED",
                "commingling_approval_date": "2024-01-02",
                "commingling_status_date": "2024-02-03",
                "approval_lease_unit_id": "LU1",
                "source_row_number": 1,
            }
        ],
    )
    write_parquet(
        data_dir,
        "df_mcp_flow_measurement_locations.parquet",
        [
            {
                "measurement_location_id": "M1",
                "fmp_number": "F1",
                "fmp_sub_location_code": "A",
                "fmp_location_name": "Meter 1",
                "fmp_name": "FMP 1",
                "fmp_status_code": "ACTIVE",
                "fmp_status_effective_date": "2024-02-01",
                "fmp_approval_date": "2024-01-01",
                "company_number": "001",
                "commingling_system_number": "S1",
                "output_measurement_location_id": None,
                "sales_measurement_location_id": None,
                "commingling_product_code": "OIL",
                "state_production_flag": "N",
                "fmp_measurement_type_code": "SALES",
                "operator_name": "Operator",
                "source_row_number": 1,
            }
        ],
    )
    write_parquet(
        data_dir,
        "df_mcp_flow_area_blocks.parquet",
        [
            {
                "lease_number": "G00001",
                "area_code": "MC",
                "block_number": "1",
                "source_row_number": 1,
            }
        ],
    )
    write_parquet(
        data_dir,
        "df_mcp_flow_lease_operators.parquet",
        [
            {
                "lease_number": "G00001",
                "operator_number": "001",
                "operator_name": "Operator",
                "source_row_number": 1,
            }
        ],
    )
    write_parquet(
        data_dir,
        "df_mcp_flow_systems.parquet",
        [
            {
                "commingling_system_number": "S1",
                "commingling_system_type_code": "CENTRAL",
                "system_name": "System 1",
                "system_location": "MC 1",
                "system_operator_number": "001",
                "operator_name": "Operator",
                "source_row_number": 1,
            }
        ],
    )


def test_platform_approval_excludes_ambiguous_full_key(tmp_path, write_parquet):
    write_parquet(
        tmp_path,
        "df_gom_structure.parquet",
        [_structure(23678, number, "G07601", "WC", "109", "A") for number in range(1, 5)],
    )
    write_parquet(
        tmp_path,
        "df_platform_approvals.parquet",
        [
            {
                "APPLICATION_NUMBER": "57",
                "LEASE_NUMBER": "G07601",
                "AREA_CODE": "WC",
                "BLOCK_NUMBER": "109",
                "PLATFORM_NAME": "A",
                "PLATFORM_APPROVAL_DATE": "2020-01-01",
                "APPLICATION_RECEIVED_DATE": "2019-12-01",
            }
        ],
    )

    result = platform_detail(tmp_path, 23678, 1, None)

    assert result["approvals"] == []
    assert result["approval_matching"]["excluded_ambiguous_count"] == 1
    assert any("matched multiple structures" in warning for warning in result["warnings"])
    assert any(
        "df_platform_authority_history.parquet" in warning
        for warning in result["warnings"]
    )


def test_platform_lifecycle_uses_exact_register_dates_when_gis_dates_are_missing(
    tmp_path, write_parquet, monkeypatch
):
    structures = [
        dict(_structure(1332, 1, "G1", "MC", "1", "A"),
             INSTALL_DATE="1/21/2004", REMOVAL_DATE="2026-11-27"),
        dict(_structure(1332, 2, "G1", "MC", "1", "B"),
             INSTALL_DATE="invalid", REMOVAL_DATE=""),
    ]
    for row in structures:
        row.update(STRUC_TYPE_CODE="PLAT", BUS_ASC_NAME="Operator", FIELD_NAME_CODE="MC",
                   WATER_DEPTH=10, MAJ_STRUC_FLAG="Y", MANNED_24_HR_FL="N")
    write_parquet(tmp_path, "df_gom_structure.parquet", structures)
    source = [
        {"COMPLEX_ID_NUM": 1332, "STRUCTURE_NUMBER": 1, "INSTALL_DATE": "2004-01-23"},
        {"COMPLEX_ID_NUM": 1332, "STRUCTURE_NUMBER": 2, "REMOVAL_DATE": ""},
    ]
    for gis in (source, None):
        monkeypatch.setattr("well_research_current._gdb_property_rows", lambda *args: (gis, []))
        removed = search_platforms(tmp_path, status="removed")["rows"]
        active = search_platforms(tmp_path, status="active")["rows"]
        assert [row["structure_number"] for row in removed] == [1]
        assert [row["structure_number"] for row in active] == [2]
        assert active[0]["install_date"] is None and active[0]["removal_date"] is None
        expected = {
            "install_date": "2004-01-23" if gis else "2004-01-21",
            "removal_date": "2026-11-27",
            "status": "removed",
        }
        assert {k: removed[0][k] for k in expected} == expected
        assert platform_detail(tmp_path, 1332, 1, None)["lifecycle"] == expected


def test_platform_detail_joins_authority_incidents_and_reports_sampling(
    tmp_path, write_parquet
):
    write_parquet(
        tmp_path,
        "df_gom_structure.parquet",
        [_structure(10, 1, "G00001", "MC", "1", "A")],
    )
    write_parquet(
        tmp_path,
        "df_platform_approvals.parquet",
        [
            {
                "APPLICATION_NUMBER": "exact",
                "LEASE_NUMBER": "G00001",
                "AREA_CODE": "MC",
                "BLOCK_NUMBER": "1",
                "PLATFORM_NAME": "A",
                "PLATFORM_APPROVAL_DATE": "2024-02-01",
                "APPLICATION_RECEIVED_DATE": "2024-01-01",
            },
            {
                "APPLICATION_NUMBER": "fallback",
                "LEASE_NUMBER": "G99999",
                "AREA_CODE": "MC",
                "BLOCK_NUMBER": "1",
                "PLATFORM_NAME": "A",
                "PLATFORM_APPROVAL_DATE": "2023-02-01",
                "APPLICATION_RECEIVED_DATE": "2023-01-01",
            },
        ],
    )
    write_parquet(
        tmp_path,
        "df_platform_leases.parquet",
        [{"LEASE_NUMBER": "G00001", "LEASE_STATUS_CD": "ACT"}],
    )
    write_parquet(
        tmp_path,
        "df_platform_right_of_ways.parquet",
        [
            {
                "SN_ROW": "ROWKEY",
                "ROW_NUMBER": "ROW-7",
                "ROW_STATUS_CD": "ACT",
                "BUS_ASC_NAME": "ROW Holder",
            }
        ],
    )
    write_parquet(
        tmp_path,
        "df_platform_right_of_use_easements.parquet",
        [
            {
                "SN_RUE": "RUEKEY",
                "RUE_NUMBER": "RUE-8",
                "TEMP": "N",
                "BUS_ASC_NAME": "RUE Holder",
            }
        ],
    )
    write_parquet(
        tmp_path,
        "df_platform_authority_history.parquet",
        [
            {
                "COMPLEX_ID_NUM": 10,
                "STRUCTURE_NUMBER": 1,
                "PLTFRM_ATH_TYPE": "LSE",
                "SURF_LEASE_NUM": "G00001",
                "STATE_LEASE_NUM": None,
                "SN_ROW_FK": None,
                "SN_RUE_FK": None,
            },
            {
                "COMPLEX_ID_NUM": 10,
                "STRUCTURE_NUMBER": 1,
                "PLTFRM_ATH_TYPE": "ROW",
                "SURF_LEASE_NUM": None,
                "STATE_LEASE_NUM": None,
                "SN_ROW_FK": "ROWKEY",
                "SN_RUE_FK": None,
            },
            {
                "COMPLEX_ID_NUM": 10,
                "STRUCTURE_NUMBER": 1,
                "PLTFRM_ATH_TYPE": "RUE",
                "SURF_LEASE_NUM": None,
                "STATE_LEASE_NUM": None,
                "SN_ROW_FK": None,
                "SN_RUE_FK": "RUEKEY",
            },
        ],
    )
    write_parquet(
        tmp_path,
        "df_platform_incidents.parquet",
        [
            {
                "ID_NUMBER": 10,
                "STRUCTURE_NUMBER": 1,
                "INC_NUMBER": "INC-2",
                "INC_ENFRC_CODE": "W",
                "STRUCTURE_NAME": "A",
                "MMS_COMPANY_NUM": "001",
                "COMPANY_NAME": "Operator",
                "INC_ISSUE_DATE": "2024-02-01",
                "INSP_DATE": "2024-01-15",
            },
            {
                "ID_NUMBER": 10,
                "STRUCTURE_NUMBER": 1,
                "INC_NUMBER": "INC-1",
                "INC_ENFRC_CODE": "C",
                "STRUCTURE_NAME": "A",
                "MMS_COMPANY_NUM": "001",
                "COMPANY_NAME": "Operator",
                "INC_ISSUE_DATE": "2023-02-01",
                "INSP_DATE": "2023-01-15",
            },
        ],
    )
    write_parquet(
        tmp_path,
        "df_platform_incident_counts.parquet",
        [{"ID_NUMBER": 10, "STRUCTURE_NUMBER": 1, "INC_COUNT": 7}],
    )

    sampled = platform_detail(tmp_path, 10, 1, 1)
    complete = platform_detail(tmp_path, 10, 1, None)

    assert {row["match_method"] for row in complete["approvals"]} == {
        "lease_location_exact",
        "unique_location_fallback",
    }
    assert [row["authority_kind"] for row in complete["authority_history"]] == [
        "federal_lease",
        "right_of_way",
        "right_of_use_and_easement",
    ]
    assert complete["authority_history"][0]["status_code"] == "ACT"
    assert complete["authority_history"][1]["holder"] == "ROW Holder"
    assert complete["incident_count"] == 2
    assert complete["reported_incident_count"] == 7
    assert len(sampled["incident_history"]) == 1
    assert sampled["sampling"]["incident_history"] == {
        "returned_count": 1,
        "total_count": 2,
        "truncated": True,
    }


def test_flow_context_mirrors_lease_measurement_and_system_joins(
    tmp_path, write_parquet
):
    _write_flow_files(tmp_path, write_parquet)

    context, coverage, warnings = flow_context(
        tmp_path, [" g00001 ", "G00001", None]
    )

    assert warnings == []
    assert coverage["status"] == "available"
    assert coverage["record_count"] == 1
    assert context is not None
    assert "do not establish physical connectivity" in context["relationship_scope"]
    lease = context["leases"][0]
    assert lease["lease_number"] == "G00001"
    assert lease["area_blocks"] == [{"area_code": "MC", "block_number": "1"}]
    assert lease["operators"][0]["operator_name"] == "Operator"
    assert lease["counts"]["measurement_locations"] == 1
    assert lease["systems"][0]["system_name"] == "System 1"
    assert lease["systems"][0]["associations"][0]["measurement_location"][
        "fmp_number"
    ] == "F1"


def test_flow_context_warns_for_each_missing_optional_enrichment(
    tmp_path, write_parquet
):
    write_parquet(
        tmp_path,
        "df_mcp_flow_lease_units.parquet",
        [
            {
                "lease_unit_number": "G00001",
                "measurement_location_id": None,
                "commingling_system_number": None,
                "source_row_number": 1,
            }
        ],
    )
    write_parquet(
        tmp_path,
        "df_mcp_flow_measurement_locations.parquet",
        [
            {
                "measurement_location_id": "unused",
                "source_row_number": 1,
            }
        ],
    )

    context, coverage, warnings = flow_context(tmp_path, ["G00001"])

    assert context is not None
    assert coverage["status"] == "partial"
    for filename in (
        "df_mcp_flow_area_blocks.parquet",
        "df_mcp_flow_lease_operators.parquet",
        "df_mcp_flow_systems.parquet",
    ):
        assert any(filename in warning for warning in warnings)

    missing_dir = tmp_path / "missing-core"
    missing_dir.mkdir()
    missing_context, missing_coverage, missing_warnings = flow_context(
        missing_dir, ["G00001"]
    )
    assert missing_context is None
    assert missing_coverage["status"] == "missing"
    assert any(
        "df_mcp_flow_lease_units.parquet" in warning
        for warning in missing_warnings
    )


def test_pipeline_products_use_or_semantics_for_comma_and_list_values(
    tmp_path, write_parquet
):
    write_parquet(
        tmp_path,
        "df_pipeline_permit_segments.parquet",
        [_permit("1", "OIL"), _permit("2", "GAS"), _permit("3", "WTR")],
    )

    comma = search_pipelines(tmp_path, product="oil, GAS", page_size=10)
    repeated = search_pipelines(tmp_path, product=["oil", "GAS,WTR"], page_size=10)

    assert {row["product_code"] for row in comma["rows"]} == {"OIL", "GAS"}
    assert {row["product_code"] for row in repeated["rows"]} == {
        "OIL",
        "GAS",
        "WTR",
    }


def test_pipeline_pressure_uses_first_source_row_on_tied_approval_dates(tmp_path, write_parquet):
    permit = _permit("6", "OIL")
    write_parquet(tmp_path, "df_pipeline_permit_segments.parquet", [
        {**permit, "source_row_number": 2, "maop_psi": "900"},
        {**permit, "source_row_number": 1, "maop_psi": "1440"},
    ])
    detail = pipeline_detail(tmp_path, "6")
    assert detail["segment"]["maop_psi"] == "1440"
    assert [r["maop_psi"] for r in detail["permit_history"]["rows"]] == ["1440", "900"]
    assert search_pipelines(tmp_path)["rows"][0]["maop_psi"] == "1440"


def test_pipeline_detail_attaches_flow_context(tmp_path, write_parquet):
    write_parquet(
        tmp_path,
        "df_pipeline_permit_segments.parquet",
        [_permit("1", "OIL")],
    )
    _write_flow_files(tmp_path, write_parquet)

    result = pipeline_detail(tmp_path, "1", sample_limit=None)

    assert result["flow_coverage"]["status"] == "available"
    assert result["flow_context"]["leases"][0]["lease_number"] == "G00001"
    assert result["sampling"]["sample_limit"] is None


def test_documents_preserve_frs_date_basis_and_order(tmp_path, write_parquet):
    base = {
        "API": "123", "DOC_TYPE": "Report", "FILE_EXT": "PDF", "FILE_SIZE": 42,
        "LEASE": "G1", "AREA": "MC", "BLOCK": "10",
    }
    dates = [
        ("created", "1/2/2001", "12/31/2020"),
        ("date", None, "5/21/1997"),
        ("time", None, "5/21/1997 2:04:05 PM"),
        ("iso", None, "1997-05-20"),
        ("invalid", None, "5/40/1997"),
    ]
    write_parquet(tmp_path, "df_frs_files_list.parquet", [
        dict(base, DOC_ID=identifier, CREATED_DATE=created, RUN_DATE=run)
        for identifier, created, run in dates
    ])
    rows = well_documents_page(tmp_path, "123", source="FRS")["rows"]
    assert [(r["document_id"], r["document_date"], r["document_date_basis"]) for r in rows] == [
        ("created", "2001-01-02T00:00:00", "CREATED_DATE"),
        ("time", "1997-05-21T14:04:05", "RUN_DATE"),
        ("date", "1997-05-21T00:00:00", "RUN_DATE"),
        ("iso", "1997-05-20T00:00:00", "RUN_DATE"),
        ("invalid", None, None),
    ]


def test_pipeline_installation_burial_uses_exact_master_flags(tmp_path, write_parquet):
    cases = {
        "1": ("Y", "Buried", "reported"), "2": ("N", "Not buried", "reported"),
        "3": ("S", "Self-burial", "reported"), "4": ("W", "Waiver", "reported"),
        "5": ("T", "Unknown code", "unknown_code"), "6": (None, "Not reported", "not_reported"),
        "7": ("  ", "Not reported", "not_reported"),
    }
    write_parquet(tmp_path, "df_pipeline_permit_segments.parquet", [
        _permit(segment, "OIL") for segment in [*cases, "11"]
    ])
    write_parquet(tmp_path, "df_pipeline_masters.parquet", [
        {"SEGMENT_NUM": int(segment), "BUR_DSGN_FL": code}
        for segment, (code, _, _) in cases.items()
    ])
    for segment, expected in cases.items():
        burial = pipeline_detail(tmp_path, segment)["installation_burial"]
        assert (burial["raw_code"], burial["meaning"], burial["status"]) == expected
        assert burial["source"] == "df_pipeline_masters.parquet"
        assert burial["field"] == "BUR_DSGN_FL"
    assert pipeline_detail(tmp_path, "11")["installation_burial"]["status"] == "no_matching_segment"


def test_pipeline_installation_burial_tolerates_unavailable_masters(tmp_path, write_parquet):
    write_parquet(tmp_path, "df_pipeline_permit_segments.parquet", [_permit("1", "OIL")])
    for broken_schema in (False, True):
        if broken_schema:
            write_parquet(tmp_path, "df_pipeline_masters.parquet", [{"SEGMENT_NUM": 1}])
            assert coverage(tmp_path, ["pipeline_masters"])[0]["status"] == "unavailable"
        result = pipeline_detail(tmp_path, "1")
        assert result["segment"]["product_code"] == "OIL"
        assert result["installation_burial"]["status"] == "source_unavailable"
        assert any("df_pipeline_masters.parquet" in warning for warning in result["warnings"])

    (tmp_path / "df_pipeline_masters.parquet").write_bytes(b"invalid parquet")
    assert pipeline_detail(tmp_path, "1")["installation_burial"]["status"] == "source_unavailable"
    assert coverage(tmp_path, ["pipeline_masters"])[0]["status"] == "unavailable"
