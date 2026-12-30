"""Definitions for the published numerical engineering reports."""

from dataclasses import dataclass


WELL_LOOKUP = "engineering/well_lookup.parquet"

# Bump only the affected reports when a calculation changes. Old manifests are v1.
REPORT_VERSIONS = {
    "reconciliation": 2, "pressure_control": 2, "sand_periods": 2, "sand_revisions": 2,
    "sands": 2, "well_tests": 2, "pressure": 2, "sand_pressure": 2,
    "completion_performance": 2, "sand_performance": 2,
}

ATLAS_EDITIONS = ("atlas_2023", "atlas_2024")
CURRENT_ATLAS_TOPICS = {"sands", "well_tests"}

# A period can still be assigned from 2024 when the older comparison is unavailable.
GEOLOGY_SOURCES = {
    "sand_revisions": ATLAS_EDITIONS,
    "sand_periods": ("atlas_2024",),
    "sand_pressure": ("atlas_2024",),
    "sand_water": ("atlas_2024",),
    "sand_performance": ("atlas_2024",),
    "hydrocarbons": ("ihl_bbg3",),
}


def latest_atlas(receipts: dict) -> str | None:
    """Choose the newest validated edition, including a retained copy after an outage."""
    for source in reversed(ATLAS_EDITIONS):
        if receipts.get(source, {}).get("status") in ("verified", "retained", "local"):
            return source
    return None


def source_info(receipts: dict, *names: str) -> list[dict]:
    """Expose the release actually used, even when a refresh retained older data."""
    sources = []
    for name in names or receipts:
        record = receipts.get(name, {})
        sources.append({
            "source": name, "status": record.get("status", "unavailable"),
            **{key: record.get(key) for key in (
                "edition", "as_of", "last_modified", "retrieved_at", "url", "warning", "archive_sha256",
            )},
        })
    return sources


def geology_releases(topic: str, receipts: dict) -> list[dict]:
    if topic in CURRENT_ATLAS_TOPICS:
        source = latest_atlas(receipts)
        if source:
            return source_info(receipts, source)
        missing = [key for key in ATLAS_EDITIONS if key in receipts]
        return source_info(receipts, *missing) if missing else []
    if topic not in GEOLOGY_SOURCES:
        return []
    names = ATLAS_EDITIONS if topic == "sand_periods" else GEOLOGY_SOURCES[topic]
    return source_info(receipts, *names)


@dataclass(frozen=True)
class Analysis:
    sort: str
    summary: str
    sources: str
    grain: str
    units: dict[str, str] | None = None


PRESSURE_RECORD_COUNTS = """count(*) FILTER (WHERE event_type IN ('apd_interval', 'apm_preventer')) AS filed_records,
    count(*) FILTER (WHERE event_type = 'war_test') AS war_test_records"""

# Expressions and identifiers are application-owned. Query values are bound separately.
ANALYSES = {
    "gas_disposition": Analysis(
        "month",
        """count_if(match_status='matched') AS matched_months,
           count_if(gas_balance_status='imbalanced') AS unbalanced_months,
           count_if(share_status='out_of_range') AS invalid_gas_shares""",
        "BSEE OGOR-A · OGOR-B", "Lease or agreement and allocation suffix / calendar month",
        {"gas": "Mcf", "shares": "fraction"},
    ),
    "platform_output": Analysis(
        "month",
        """count(DISTINCT (complex_id,structure_number)) AS platform_count,
           count(water_cut_change) AS continuous_platform_months,
           count_if(chronology_status <> 'no_conflict') AS platform_date_conflicts""",
        "BSEE Production by Platform · Platform Structures", "Gulf complex and structure number / production month",
        {"liquids": "bbl/day", "gas": "Mcf/day", "equivalent": "BOE/day", "water_cut": "fraction"},
    ),
    "storm_exposure": Analysis(
        "survey_received_date",
        """count(DISTINCT segment_number) AS distinct_pipe_segments,
           count(reported_exposure_ft) AS quantified_surveys,
           count(corrective_action_submittal_id) AS linked_actions,
           count(corrective_completion_date) AS documented_completions""",
        "BSEE Pipeline Permits · Pipeline Master", "Segment and post-hurricane survey filing",
    ),
    "pipeline_repairs": Analysis(
        "repair_received_date",
        """count(DISTINCT segment_number) AS distinct_pipe_segments,
           count(repair_to_service_days) AS timed_repairs""",
        "BSEE Pipeline Permits", "Segment and repair filing with a dated return in the same filing or within 366 days",
    ),
    "casing_requests": Analysis(
        "submitted_date",
        """count(DISTINCT api) AS wells,
           count(DISTINCT api) FILTER (WHERE repair_application_count>1) AS repeat_filing_wells,
           count(war_evidence_date) AS with_dated_text""",
        "BSEE APM · WAR · Borehole", "Distinct casing pressure repair application on an exact API",
    ),
    "intervention_results": Analysis(
        "war_evidence_date",
        """count(DISTINCT api) AS wells,
           count(DISTINCT application_id) AS unique_applications,
           count(DISTINCT war_report_id) FILTER (WHERE war_evidence_count=1) AS dated_reports""",
        "BSEE APM · WAR · OGOR-A", "Application, requested activity and number of months after a dated WAR match",
    ),
    "formation_progress": Analysis(
        "report_end",
        """count(DISTINCT api) AS wells,
           count(net_advance_ft_per_day) AS bounded_pairs,
           count_if(crossed_marker_count > 0) AS marker_crossings""",
        "BSEE EOR · WAR · Borehole", "Successive drilling report end dates on one borehole, bounded by reported markers",
    ),
    "salt_shoes": Analysis(
        "spud_date",
        """count(DISTINCT api) AS wells,
           count(traversal_change_ft) AS paired_salt,
           count(base_minus_shoe_change_ft) AS paired_shoes""",
        "BSEE APD · EOR · WAR · Borehole", "API and identified salt body",
    ),
    "perforation_clearance": Analysis(
        "eor_status_date",
        """count(DISTINCT api) AS wells,
           count(shoe_clearance_ft) AS measurable_clearances,
           count(DISTINCT api) FILTER (WHERE workover_war_count > 0) AS later_workover_wells""",
        "BSEE EOR · WAR · APM", "EOR perforation interval / preceding casing inventory / later workover records",
    ),
    "cement_comparison": Analysis(
        "cement_difference_pct",
        """count(DISTINCT api) AS wells,
           count(cement_difference_ft3) AS comparable_strings,
           count_if(cement_difference_ft3 > 0) AS above_plan""",
        "BSEE APD 0123S · WAR 0133 · Borehole", "First reported geometry / most recent eligible prior APD",
        {"cement": "ft³", "diameter": "in", "depth": "ft", "cement_difference_pct": "%"},
    ),
    "liner_overlap": Analysis(
        "overlap_ft",
        """count(DISTINCT api) AS wells,
           count(overlap_ft) AS matched_overlaps,
           count(overlap_max_inclination_deg) AS surveyed_overlaps""",
        "BSEE WAR · Directional Survey · Borehole", "Distinct reported liner and enclosing string geometry on an API",
    ),
    "mud_window": Analysis(
        "report_end",
        """count(DISTINCT api) AS wells,
           count(reported_below_fracture_ppg) AS mud_references,
           count_if(comparison_status = 'interval_bottom_reference') AS nominal_mud_pairs""",
        "BSEE APD · WAR · Borehole", "API / WAR with APD status date no later than the report start",
        {"pressure_window": "ppg", "mud_weight": "ppg", "depth": "ft"},
    ),
    "pressure_profiles": Analysis(
        "test_date",
        """count(DISTINCT api) AS wells,
           count(DISTINCT profile_id) AS profile_pairs,
           count(pressure_change_psi) AS compared_stations,
           count(DISTINCT profile_id) FILTER (WHERE opposite_changes) AS opposite_profiles""",
        "BSEE Bottomhole Pressure Survey · API completions · OGOR-A", "Adjacent surveys on one completion and reservoir at identical MD and TVD",
        {"pressure": "psia", "change": "psi", "gradient": "psi/ft", "shut-in": "hours", "depth": "ft",
         "oil": "bbl", "water": "bbl", "gas": "Mcf"},
    ),
    "test_performance": Analysis(
        "test_date",
        """count(DISTINCT api) AS wells,
           count(oil_producing_ratio) AS oil_rate_pairs,
           count(gas_producing_ratio) AS gas_rate_pairs""",
        "BSEE Well Test 5140 / 5142 · API completions · OGOR-A", "Test file / page / row and the next three full months on one completion",
        {"oil": "bbl", "gas": "Mcf", "rate": "per day", "ratio": "fraction", "test_hours": "hours"},
    ),
    "sand_performance": Analysis(
        "oil_bbl_per_100ft",
        """count(DISTINCT api) AS wells,
           count(DISTINCT sand_id) AS distinct_sands,
           count(oil_bbl_per_100ft) FILTER (WHERE sand_id IS NOT NULL) AS property_comparisons""",
        "BOEM 2024 Sands Atlas · BSEE EOR · OGOR-A", "Completion record by exact dated Atlas sand assignment",
    ),
    "interval_overlap": Analysis(
        "uncovered_length_ft",
        """count(DISTINCT api) AS wells,
           count_if(overlap_status='no_recorded_overlap') AS without_overlap,
           count_if(overlap_status='no_perforation_records') AS no_shot_evidence""",
        "BSEE EOR · Borehole", "Reported hydrocarbon interval against all perforations on the same borehole",
    ),
    "completion_performance": Analysis(
        "completion_date",
        """count(DISTINCT api) AS wells,
           count_if(first_year_status = 'complete_year') AS complete_years,
           count(show_coverage_pct) AS linked_shows""",
        "BSEE EOR · API completions · OGOR-A", "EOR completion record and the first 12 full months after completion",
    ),
    "casing_cuts": Analysis(
        "first_cut_date",
        """count(DISTINCT api) AS wells,
           count_if(cutting_dates > 1) AS multiple_cut_dates,
           round(100 * count_if(cutting_dates > 1) / nullif(count(cutting_dates), 0), 1) AS multiple_cut_pct,
           count_if(incomplete_cuts > 0) AS incomplete_cut_reports""",
        "BSEE EOR · Borehole", "Abandonment report with reported cuts below mudline",
    ),
    "sand_revisions": Analysis(
        "sand_id",
        """count_if(status='assessment_changed') AS revised_assessments,
           count_if(status='added') AS sands_added, count_if(status='absent_from_2024') AS sands_removed""",
        "BOEM Sands Atlas 2023 and 2024", "SN_FORMSAND across editions",
        {f"{edition}_{property_name}": unit for edition in ("prior", "current") for property_name, unit in {
            "acres": "acres", "tvdss_ft": "ft", "thickness_ft": "ft", "porosity_pct": "%",
            "water_saturation_pct": "%", "permeability_md": "mD", "initial_pressure_psi": "psi",
            "original_oil_bbl": "bbl", "cumulative_oil_bbl": "bbl", "oil_reserves_bbl": "bbl",
            "original_gas_mcf": "Mcf", "cumulative_gas_mcf": "Mcf", "gas_reserves_mcf": "Mcf",
        }.items()},
    ),
    "sand_periods": Analysis(
        "first_month",
        """count(DISTINCT api) AS wells,
           sum(months) FILTER (WHERE assignment='matched') AS assigned_months,
           sum(months) FILTER (WHERE assignment<>'matched') AS unassigned_months""",
        "BOEM Sands Atlas · BSEE completion history · OGOR-A",
        "API / lease / production interval / completion date; single oil-product records",
        {"oil_bbl": "bbl", "water_bbl": "bbl"},
    ),
    "sand_pressure": Analysis(
        "gap_psi",
        """count(DISTINCT sand_id) AS distinct_sands, max(gap_psi) AS max_gap_psi""",
        "BSEE bottomhole pressure surveys · BOEM 2024 Sands Atlas · BSEE completion history",
        "Same sand ID and field / two API, lease, completion, reservoir and survey dates",
        {"pressure_a_psia": "psia", "pressure_b_psia": "psia", "gap_psi": "psi",
         **dict.fromkeys(("md_a_ft", "md_b_ft", "tvd_a_ft", "tvd_b_ft", "subsea_a_ft", "subsea_b_ft",
                          "tvd_difference_ft", "subsea_difference_ft"), "ft"),
         "shut_in_a_hr": "h", "shut_in_b_hr": "h", "days_apart": "days"},
    ),
    "sand_water": Analysis(
        "month",
        """count_if(reversed) AS reversal_months, count(DISTINCT lease) AS leases""",
        "OGOR-A · BOEM 2024 Sands Atlas · BSEE completion history",
        "Field / lease / month / two APIs / two dated sand IDs",
        {**dict.fromkeys(("cut_1a", "cut_1b", "cut_2a", "cut_2b"), "fraction"),
         **{f"{product}_{stream}_bbl": "bbl" for product in ("oil", "water")
            for stream in ("1a", "1b", "2a", "2b")}, "min_liquid_bbl": "bbl", "min_days": "days"},
    ),
    "hydrocarbons": Analysis(
        "overlap_ft",
        """count(DISTINCT api) AS wells, count(DISTINCT (sale,source_table,source_row)) AS ihl_records,
           count_if(comparison_status='oil_gas_disagreement') AS fluid_disagreements""",
        "BOEM Indicated Hydrocarbon List · BSEE EOR intervals · WAR logging runs",
        "Sale / source table / source row and overlapping EOR report / interval ID",
        dict.fromkeys(("ihl_top_md_ft", "ihl_base_md_ft", "eor_top_md_ft", "eor_base_md_ft",
                       "overlap_top_md_ft", "overlap_base_md_ft", "overlap_ft"), "ft"),
    ),
    "sands": Analysis(
        "permeability_md",
        """count(DISTINCT api) AS wells, count(DISTINCT sand_id) AS distinct_sands,
           count(*) FILTER (WHERE match_status = 'matched') AS linked""",
        "BOEM {edition} Sands Atlas · {edition}xref_oper-comp",
        "Completion API / lease / PIC to BOEM field / play number / sand within the selected Atlas edition",
        units={
            "porosity_pct": "%", "water_saturation_pct": "%", "permeability_md": "mD",
            "sand_tvdss_ft": "ft", "net_thickness_ft": "ft",
            "initial_pressure_psi": "psi", "initial_temperature_f": "°F",
            "pressure_gradient_psi_ft": "psi/ft", "temperature_gradient_f_100ft": "°F/100 ft",
            "oil_api_gravity": "°API", "gas_specific_gravity": "relative to air",
            "solution_gor_scf_stb": "scf/stb", "atlas_gor": "Mcf/bbl",
            "initial_gas_fvf": "scf/cf", "initial_oil_fvf": "bbl/stb",
        },
    ),
    "well_tests": Analysis(
        "test_date",
        """count(DISTINCT api) AS wells,
           count(*) FILTER (WHERE oil_api_gravity > 0) AS oil_gravity_tests,
           count(*) FILTER (WHERE gas_specific_gravity > 0) AS gas_gravity_tests""",
        "BSEE Well Test 5140 / 5142 · BOEM {edition} Sands Atlas",
        "PDF file / page / row. Atlas lookup by API / lease / field / producing interval",
        units={
            "test_hours": "hours", "oil_api_gravity": "°API", "atlas_oil_api_gravity": "°API",
            "gas_specific_gravity": "relative to air", "atlas_gas_specific_gravity": "relative to air",
            "oil_bbl_per_day": "bbl/day", "gas_mcf_per_day": "Mcf/day", "water_bbl_per_day": "bbl/day",
            "gas_oil_ratio": "as reported", "flowing_tubing_pressure": "psi",
            "shut_in_pressure": "psi", "casing_line_pressure": "psi",
            "shut_in_bottomhole_pressure": "unit unverified",
        },
    ),
    "chemistry": Analysis(
        "source_date",
        """count(DISTINCT api) AS wells, count(DISTINCT (source_type, source_id)) AS source_records,
           count(*) FILTER (WHERE is_uncertain) AS review_values""",
        "BSEE WAR · APM",
        "API / report or application / source row / character offsets",
        units={"value": "per row in unit", "value_high": "per row in unit"},
    ),
    "history": Analysis(
        "oil_bbl",
        """count(*) FILTER (WHERE historical_months > 0) AS with_history,
           count(*) FILTER (WHERE history_coverage = 'before_1996') AS history_only,
           count(*) FILTER (WHERE producing_months > 0) AS ever_produced""",
        "OGOR-A · Borehole", "API",
    ),
    "drilling": Analysis(
        "report_end",
        """count(DISTINCT api) AS wells, count(md_change_ft) AS depth_pairs,
           count(*) FILTER (WHERE depth_status <> 'usable') AS flagged""",
        "WAR · Borehole", "SN_WAR",
    ),
    "mud": Analysis(
        "report_end",
        """count(DISTINCT api) AS wells, count(weight_change_ppg) AS weight_pairs,
           count(*) FILTER (WHERE observation_status <> 'usable') AS flagged""",
        "WAR · Borehole", "SN_WAR",
    ),
    "casing": Analysis(
        "absolute_difference_ft",
        """count(DISTINCT api) AS wells, count(md_difference_ft) AS depth_pairs,
           count(*) FILTER (WHERE match_status = 'ambiguous_sections') AS ambiguous_sections""",
        "APD · WAR · Borehole", "API / APD / WAR / type / diameter",
    ),
    "pressure_control": Analysis(
        "event_date",
        f"count(DISTINCT api) AS wells, {PRESSURE_RECORD_COUNTS}",
        "BSEE APD · APM · WAR · Borehole",
        "API / APD casing interval, APM preventer or in-period WAR test report",
        units={"pressure": "psi", "bore_in": "in"},
    ),
    "logging_runs": Analysis(
        "log_date",
        """count(DISTINCT api) AS wells, count(*) FILTER (WHERE station_count > 0) AS runs_with_stations,
           count(*) FILTER (WHERE station_count = 0) AS runs_without_stations""",
        "BSEE WAR Open Hole Runs / Tools · Azimuth Survey · Borehole",
        "API / SN_WAR / SN_OPEN_HOLE / survey station MD",
        units={"measured_depth": "ft", "inclination": "degrees"},
    ),
    "operations": Analysis(
        "application_count",
        """count(DISTINCT company_number) AS companies, count(DISTINCT suboperation_code) AS activities,
           sum(application_count) AS application_activity_pairs""",
        "APM · Suboperations · Borehole", "Year / company / field / operation / suboperation / water depth",
    ),
    "casing_repairs": Analysis(
        "submitted_date",
        """count(DISTINCT api) AS wells, count(DISTINCT company_number) AS companies,
           count(war_report_id) AS war_candidates""",
        "APM · WAR · Borehole", "SN_APM",
    ),
    "workovers": Analysis(
        "planned_start_date",
        """count(DISTINCT api) AS wells, count(*) FILTER (WHERE war_overlap_count > 0) AS war_candidates,
           count(*) FILTER (WHERE analysis_status = 'comparable_reported_windows') AS comparable_windows""",
        "APM · WAR · EOR · OGOR-A", "SN_APM / API / month",
    ),
    "completions": Analysis(
        "oil_bbl",
        """count(DISTINCT api) AS wells, count(*) FILTER (WHERE match_status = 'matched') AS linked,
           sum(reported_months) FILTER (WHERE match_status = 'ambiguous') AS ambiguous_months""",
        "API Well Completions · OGOR-A", "API / lease / interval / completion dates",
    ),
    "reservoirs": Analysis(
        "oil_bbl",
        """count(DISTINCT api) AS wells, count(*) FILTER (WHERE match_status = 'matched') AS linked,
           count(*) FILTER (WHERE perforation_count = 1 AND match_status = 'matched') AS single_interval""",
        "EOR · API Well Completions · OGOR-A", "SN_EOR_WELL_COMP",
    ),
    "pressure": Analysis(
        "test_date",
        """count(DISTINCT api) AS wells, count(pressure_change_source) AS pressure_pairs,
           count(*) FILTER (WHERE production_match_status = 'matched_completion_month') AS linked""",
        "BHP Survey · OGOR-A", "API / lease / field / completion / reservoir / test date",
        {"pressure_at_depth_source": "psia", "prior_pressure_at_depth_source": "psia",
         "pressure_change_source": "psi", "shut_in_pressure_source": "psia", "shut_in_time_source": "h"},
    ),
    "idle_wells": Analysis(
        "days_since_temporary_abandonment",
        """count(last_positive_production_month) AS ever_produced,
           count(*) FILTER (WHERE has_estimate_record) AS with_estimates,
           count(*) FILTER (WHERE days_since_temporary_abandonment >= 1095) AS long_ta""",
        "Borehole · OGOR-A · Decommissioning", "API",
    ),
    "subsea": Analysis(
        "consecutive_zero_activity_months",
        """count(*) FILTER (WHERE zero_activity_12_months) AS zero_12,
           count(*) FILTER (WHERE zero_activity_24_months) AS zero_24,
           count(*) FILTER (WHERE zero_activity_36_months) AS zero_36""",
        "Borehole · OGOR-A · Decommissioning", "API",
    ),
    "clearance": Analysis(
        "structure_removal_date",
        """count(DISTINCT complex_id) AS complexes,
           count(*) FILTER (WHERE clearance_evidence_status = 'clearance_date_missing_in_both_sources')
               AS missing_clearance,
           sum(clearance_p50_usd) FILTER (WHERE clearance_evidence_status = 'clearance_date_missing_in_both_sources')
               AS missing_clearance_p50_usd""",
        "Platform Structures · Removals · Decommissioning", "Complex / structure",
    ),
    "pipeline_retirement": Analysis(
        "latest_application_approval_date",
        """count(latest_approved_application_id) AS approved_segments,
           count(*) FILTER (WHERE latest_approved_application_id IS NOT NULL
               AND latest_completion_report_id IS NULL AND has_segment_record AND abandonment_date IS NULL)
               AS missing_completion,
           count(*) FILTER (WHERE extension_on_or_after_latest_approval) AS extensions""",
        "Pipeline Permits · Submittals · Approvals · Decommissioning", "SEGMENT_NUM",
    ),
    "discovery": Analysis(
        "discovery_date",
        """count(DISTINCT field_code) AS fields, count(DISTINCT lease) AS leases,
           count(DISTINCT field_code) FILTER (WHERE discovery_to_first_production_days IS NOT NULL)
               AS dated_fields""",
        "Deepwater Qualified Fields · Lease · Borehole", "Field / lease",
    ),
    "plans": Analysis(
        "plan_received_date",
        """count(DISTINCT plan_id) AS plans, count(DISTINCT apd_id) AS permits,
           count(DISTINCT api) FILTER (WHERE spud_date IS NOT NULL) AS spudded""",
        "Plans · APD · Borehole · OGOR-A", "Plan code + number / APD / role",
    ),
    "assignments": Analysis(
        "received_date",
        """count(DISTINCT lease) AS leases, count(approved_date) AS approved_rows,
           count(returned_date) AS returned_rows""",
        "Assignments · Lease", "Lease / dates / type / parties / remarks",
    ),
    "meters": Analysis(
        "associated_lease_count",
        """count(DISTINCT fmp_number) AS fmp_count,
           count(DISTINCT measurement_location_id) FILTER (WHERE associated_lease_count > 1)
               AS shared_locations,
           count(*) FILTER (WHERE measurement_location_id IS NULL) AS unresolved_equipment""",
        "FMP · Meters / Tanks · MCP", "FMP / measurement location / equipment",
    ),
    "compliance": Analysis(
        "year",
        """count(DISTINCT company_number) AS companies, sum(inspections) AS inspections,
           sum(notice_count) AS notice_count""",
        "INC · Inspections (Gulf)", "Company / year",
    ),
    "incidents": Analysis(
        "incident_date",
        """count(DISTINCT lease) AS leases,
           count(*) FILTER (WHERE coverage = 'both_reported') AS complete_windows,
           count(*) FILTER (WHERE coverage = 'missing_lease') AS missing_lease""",
        "Accident Investigations · OGOR-A", "Incident / lease / month",
    ),
    "scans": Analysis(
        "imported_date",
        """count(DISTINCT api) AS wells, count(api) AS linked, sum(pages) AS pages""",
        "Scanned Well Files · Borehole", "DOC_ID / API",
    ),
    "reconciliation": Analysis(
        "month",
        """count(*) FILTER (WHERE comparison_status = 'agrees') AS agrees,
           count(*) FILTER (WHERE comparison_status = 'different') AS different,
           count(*) FILTER (WHERE comparison_status IN ('lease_only','ogor_only')) AS one_source""",
        "Lease Production · OGOR-A", "Lease / month",
    ),
}


# The timeline counts the same grain as the table, except where one plan,
# field or application appears under several related records.
ANNUAL_SERIES = {
    "gas_disposition": ("year(month)", "count(*)"),
    "platform_output": ("year(month)", "count(DISTINCT (complex_id,structure_number))"),
    "storm_exposure": ("year(survey_received_date)", "count(*)"),
    "pipeline_repairs": ("year(repair_received_date)", "count(*)"),
    "casing_requests": ("year(submitted_date)", "count(*)"),
    "intervention_results": ("year(submitted_date)", "count(DISTINCT application_id)"),
    "formation_progress": ("year(report_end)", "count(*)"),
    "salt_shoes": ("year(spud_date)", "count(*)"),
    "perforation_clearance": ("year(eor_status_date)", "count(*)"),
    "cement_comparison": ("year(report_start)", "count(*)"),
    "liner_overlap": ("year(first_report_date)", "count(*)"),
    "mud_window": ("year(report_end)", "count(*)"),
    "test_performance": ("year(test_date)", "count(*)"),
    "completion_performance": ("year(completion_date)", "count(*)"),
    "casing_cuts": ("year(first_cut_date)", "count(*)"),
    "pressure_control": ("year(event_date)", "count(*)"),
    "logging_runs": ("year(log_date)", "count(*)"),
    "sands": ("year(sand_discovery_date)", "count(DISTINCT sand_id)"),
    "well_tests": ("year(test_date)", "count(*)"),
    "chemistry": ("year(source_date)", "count(*)"),
    "history": ("year(first_producing_month)", "count(*)"),
    "completions": ("year(completion_date)", "count(DISTINCT completion_id)"),
    "reservoirs": ("year(eor_status_date)", "count(DISTINCT eor_completion_id)"),
    "reconciliation": ("year(month)", "count(*) FILTER (WHERE comparison_status = 'different')"),
    "casing": ("year(report_date)", "count(md_difference_ft)"),
    "operations": ("year", "sum(application_count)"),
    "casing_repairs": ("year(submitted_date)", "count(*)"),
    "workovers": ("year(planned_start_date)", "count(*)"),
    "idle_wells": ("year(temporary_abandonment_date)", "count(*)"),
    "clearance": ("year(coalesce(structure_removal_date, history_removal_date))", "count(*)"),
    "pipeline_retirement": ("year(latest_application_approval_date)", "count(*)"),
    "discovery": ("year(discovery_date)", "count(DISTINCT field_code)"),
    "plans": ("year(plan_received_date)", "count(DISTINCT plan_id)"),
    "assignments": ("year(received_date)", "count(*)"),
    "compliance": ("year", "sum(notice_count)"),
    "incidents": ("year(incident_date)", "count(*)"),
    "scans": ("year(imported_date)", "count(*)"),
}


PRESETS = {
    "gas_disposition": ("share_status:eq:valid", "flare_vent_gas_mcf:gte:1", "gas_balance_status:eq:balanced"),
    "platform_output": ("producing_wells:gte:1", "water_cut_change:filled:"),
    "storm_exposure": ("survey_evidence_status:eq:accepted_filing", "reported_exposure_ft:filled:"),
    "pipeline_repairs": ("repair_to_service_days:filled:",),
    "casing_requests": ("prior_application_count:gte:1",),
    "intervention_results": ("war_evidence_status:eq:dated_war_evidence", "oil_change_bbl_per_day:filled:"),
    "formation_progress": ("net_advance_ft_per_day:filled:",),
    "salt_shoes": ("base_minus_shoe_change_ft:filled:",),
    "perforation_clearance": ("match_status:eq:matched", "workover_war_count:gte:1"),
    "cement_comparison": ("match_status:eq:matched",),
    "liner_overlap": ("match_status:eq:matched", "overlap_max_inclination_deg:filled:"),
    "mud_window": ("reported_below_fracture_ppg:filled:",),
    "pressure_profiles": ("station_status:eq:comparable",),
    "test_performance": ("match_status:eq:comparable",),
    "sand_performance": ("atlas_status:eq:matched", "oil_bbl_per_100ft:filled:"),
    "interval_overlap": ("overlap_status:eq:no_recorded_overlap",),
    "completion_performance": ("first_year_status:eq:complete_year", "show_coverage_pct:filled:"),
    "casing_cuts": ("cutting_dates:gte:2", "incomplete_cuts:eq:0"),
    "sand_revisions": ("status:eq:assessment_changed",),
    "sand_periods": ("assignment:eq:multiple_completion_records",),
    "sand_pressure": ("gap_psi:gte:1000",),
    "sand_water": ("reversed:eq:true",),
    "hydrocarbons": ("comparison_status:eq:oil_gas_disagreement",),
    "sands": ("match_status:eq:matched", "interval_sand_count:eq:1",),
    "well_tests": ("gravity_status:eq:both_positive",),
    "chemistry": ("fluid_context:eq:produced_gas", "is_uncertain:eq:false",),
    "history": ("historical_months:gte:1",),
    "completions": ("match_status:eq:matched",),
    "reservoirs": ("match_status:eq:matched", "perforation_count:eq:1",),
    "pressure": ("comparison_tvd_ft:filled:", "production_match_status:eq:matched_completion_month",),
    "reconciliation": ("comparison_status:eq:different",),
    "drilling": ("depth_status:eq:usable", "activity_code:eq:DRL",),
    "mud": ("observation_status:eq:usable",),
    "casing": ("absolute_difference_ft:gte:100",),
    "pressure_control": ("wellhead_rating_psi:gte:20000",),
    "logging_runs": ("method:eq:WIRELINE", "max_inclination_deg:gte:60",),
    "operations": ("suboperation_code:eq:CASING",),
    "casing_repairs": ("war_match_scope:eq:planned_start_overlap",),
    "workovers": ("analysis_status:eq:comparable_reported_windows", "war_match_status:eq:one_war_overlap",),
    "idle_wells": ("days_since_temporary_abandonment:gte:1095", "last_positive_production_month:filled:",),
    "subsea": ("consecutive_zero_activity_months:gte:12", "last_positive_production_month:filled:",),
    "clearance": ("clearance_evidence_status:eq:clearance_date_missing_in_both_sources", "clearance_p50_usd:gte:1",),
    "pipeline_retirement": ("latest_approved_application_id:filled:", "latest_completion_report_id:empty:", "has_segment_record:eq:true", "abandonment_date:empty:",),
    "meters": ("associated_lease_count:gte:2",),
    "discovery": ("discovery_to_first_production_days:filled:",),
    "plans": ("spud_date:filled:",),
    "assignments": ("approved_date:filled:", "returned_date:empty:",),
    "compliance": ("coverage:eq:both_reported", "inspections:gte:100",),
    "incidents": ("coverage:eq:both_reported",),
    "scans": ("match_status:eq:unmatched",),
}
