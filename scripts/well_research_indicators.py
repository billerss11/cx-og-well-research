"""Well-level engineering metrics and source records for a Gulf selection."""

from __future__ import annotations

import hashlib
import math
import re
from calendar import monthrange
from collections import defaultdict
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import duckdb

import well_research_indicator_sql as sql
from well_research_bhp import comparable_bhp
from well_research_h2s import H2S_NOTES, h2s_history
from well_research_sources import Sources
from well_research_current import ResearchDataError


class GulfEngineeringVersionChanged(ResearchDataError):
    """The data changed while an engineering selection was being read."""


_SCENARIOS = ("p50", "p70", "p90", "deterministic")
_APM_SOURCES = ("df_apm_applications", "df_apm_questions", "df_apm_question_responses")
_H2S_EXTRA = ("df_apd_main", "df_apd_geologic", "df_WAR", "df_apm_main_prop_narrative")
_SOURCE_NAMES = (
    "df_boreholes", "df_gom_production", "df_wellpath_metrics",
    "df_WAR_main", "raw_war_main_prop", "df_mv_war_tubular_summaries",
    *_APM_SOURCES, "df_bhp_survey", "df_mv_decom_cost_spud_well",
)
_SUBSEA_COMPLETIONS = {
    "underwater completion without a protective dome.",
    "an underwater completion with a protective dome.",
}

UNITS = {
    "monthly_oil_bbl": "bbl", "monthly_gas_mcf": "Mcf",
    "cumulative_oil_bbl": "bbl", "cumulative_gas_mcf": "Mcf",
    "months_since_last_production": "months", "zero_activity_months": "months",
    "total_md_ft": "ft", "tvd_ft": "ft", "reported_water_depth_ft": "ft",
    "max_inclination_deg": "degrees", "horizontal_displacement_m": "m",
    "casing_diameters_in": "in", "max_casing_diameter_in": "in",
    "workover_count": "distinct workover activity reports",
    "workover_application_count": "distinct planned workover applications",
    "workover_application_undated_count": "distinct applications with no planned start date",
    "temperature_f": "°F", "pressure_psi": "psia", "pressure_test_tvd_ft": "ft",
    "pressure_test_md_ft": "ft", "pressure_test_depth_ft": "ft",
    "temporary_abandonment_days": "days", "abandonment_cost_usd": "USD",
    "h2s_value": "as reported in h2s_unit", "co2_value": "as reported in co2_unit",
}
SOURCES = {
    "borehole": "BSEE Borehole register (df_boreholes), published record",
    "production": "BSEE OGOR-A by well and reporting month (df_gom_production)",
    "survey": "Published directional survey metrics (df_wellpath_metrics)",
    "casing": "BSEE WAR reported casing and liner specifications (df_mv_war_tubular_summaries)",
    "operations": "BSEE WAR activity properties (raw_war_main_prop; df_WAR_main)",
    "workover_applications": "Engineering workover report (BSEE APM applications by planned start date)",
    "h2s_designation": "BSEE APM answers to the well H₂S question",
    "chemistry": "Engineering chemistry observations from BSEE WAR and APM source text",
    "bottomhole_tests": "BSEE Bottomhole Pressure Survey (df_bhp_survey; BOEM-0140)",
    "abandonment": "BSEE installed well decommissioning estimates (df_mv_decom_cost_spud_well)",
}
_METRIC_SOURCES = {
    **SOURCES,
    **dict.fromkeys(("operator", "reported_status", "subsea_completion_type", "total_md_ft", "tvd_ft", "reported_water_depth_ft", "temporary_abandonment_days"), SOURCES["borehole"]),
    **dict.fromkeys(("production_status", "monthly_oil_bbl", "monthly_gas_mcf", "cumulative_oil_bbl", "cumulative_gas_mcf", "last_producing_month", "months_since_last_production", "zero_activity_months"), SOURCES["production"]),
    **dict.fromkeys(("max_inclination_deg", "horizontal_displacement_m"), SOURCES["survey"]),
    **dict.fromkeys(("casing_diameters_in", "max_casing_diameter_in"), SOURCES["casing"]),
    **dict.fromkeys(("workover_count", "latest_operation_date", "latest_operation_type"), SOURCES["operations"]),
    "workover_application_count": SOURCES["workover_applications"],
    **dict.fromkeys(("h2s_ever_yes", "h2s_latest_response", "h2s_latest_response_date"), SOURCES["h2s_designation"]),
    **dict.fromkeys(("h2s_value", "co2_value"), SOURCES["chemistry"]),
    **dict.fromkeys(("temperature_f", "pressure_psi"), SOURCES["bottomhole_tests"]),
    "water_depth_ft": SOURCES["borehole"],
    **dict.fromkeys(("abandonment_cost_usd", "abandonment_cost_effective_date"), SOURCES["abandonment"]),
}
_NOTES = (
    "Production totals cover reported volumes. Missing and incomplete months are identified separately.",
    "Borehole status, operator, completion type and undated directional surveys describe the published record.",
    "Horizontal displacement is maximum departure from the first survey station.",
    "Workover counts cover linked WAR activity reports. One intervention can appear in several reports.",
    "Planned workover counts cover distinct APM applications by planned start date.",
    "The pressure metric uses the deepest usable TVD at the latest test date. If TVD is unavailable, it uses measured depth from a single identified completion and reservoir.",
    "Pressure and temperature metrics exclude survey readings flagged as suspect or unverified. The pressure metric uses absolute readings.",
    "Cost estimates are dated BSEE scenario values. Entries without a positive value in the selected scenario remain in the evidence.",
    "APM answers have no separate response date. They use the application submission date when present, then its status date.",
    "Gas dates describe a stated test date when available. Source report dates can refer to earlier tests.",
)
_DEFAULTS = dict.fromkeys((
    *UNITS, "operator", "reported_status", "reported_status_date", "subsea_completion_type",
    "last_reported_month", "last_producing_month", "latest_operation_date", "latest_operation_type",
    "latest_operation_source_id", "h2s_ever_yes", "h2s_latest_response_date",
    "h2s_latest_response_source_id", "temperature_test_date", "pressure_test_date",
    "pressure_test_depth_basis", "workover_application_date_basis",
    "temporary_abandonment_date", "abandonment_cost_effective_date", "abandonment_cost_source",
    "reported_production_months", "missing_production_months", "incomplete_production_months",
    *(f"{gas}_{field}" for gas in ("h2s", "co2")
      for field in ("unit", "date", "date_basis", "source_date", "stated_test_date",
                    "qualifier", "value_text", "evidence_text", "source_id", "source_table")),
))
_DEFAULTS.update(
    production_status="unknown", production_coverage="unreported", monthly_coverage="unreported",
    zero_activity_status="unreported", latest_operation_status="unreported", workover_application_status="unreported",
    h2s_latest_response="unknown", h2s_response_status="no_question",
    h2s_measurement_status="not_measured", co2_measurement_status="not_measured",
    temperature_status="unreported", pressure_status="unreported",
    temporary_abandonment_status="unknown", abandonment_cost_status="no_estimate",
)

_EVIDENCE_QUERIES = (
    ("apm_h2s", _APM_SOURCES, sql.APM_ANSWERS),
    ("chemistry", ("chemistry",), sql.CHEMISTRY),
    ("abandonment_cost", ("df_mv_decom_cost_spud_well",), sql.COSTS),
)


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_size, stat.st_mtime_ns


@lru_cache(maxsize=8)
def _latest_month(path: Path, stamp: tuple[int, int]) -> date | None:
    with duckdb.connect() as connection:
        return connection.execute("""
            SELECT date_trunc('month', max("Production Date"))::DATE
            FROM read_parquet(?)
        """, [str(path)]).fetchone()[0]


def _parse_month(value: str) -> date:
    if re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value) and not value.startswith("0000"):
        return date.fromisoformat(value + "-01")
    raise ValueError("Cutoff month must have the form YYYY-MM.")


def _records(connection: duckdb.DuckDBPyConnection, query: str) -> list[dict]:
    cursor = connection.execute(query)
    columns = [field[0] for field in cursor.description]
    return [dict(zip(columns, values)) for values in cursor.fetchall()]


def _json_value(value):
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, (float, Decimal)) and not math.isfinite(value):
        return None
    if isinstance(value, Decimal):
        return float(value)
    return value.isoformat() if isinstance(value, date) else value


def _json_row(row: dict) -> dict:
    return {key: _json_value(value) for key, value in row.items()}


def _as_of(row: dict, cutoff: date | None) -> bool:
    measurement = row["evidence_date"]
    available = row.get("source_date")
    return bool(cutoff and measurement and measurement <= cutoff and (available is None or available <= cutoff))


def _answers(rows: list[dict], cutoff: date | None) -> dict:
    dated = [row for row in rows if _as_of(row, cutoff)]
    answers = [row for row in dated if row["answer"]]
    undated = [row["answer"] for row in rows if row["answer"] and row["evidence_date"] is None]
    if not answers:
        status = "no_dated_question"
        if undated:
            status = "undated_answer"
        elif any(row["response_code"] or row["evidence_text"] for row in dated):
            status = "unclassified_response"
        elif dated:
            status = "no_response"
        return {"h2s_response_status": status}

    latest_date = max(row["evidence_date"] for row in answers)
    latest = [row for row in answers if row["evidence_date"] == latest_date]
    values = {row["answer"] for row in latest}
    ids = {row["source_id"] for row in latest}
    affirmative = any(row["answer"] == "yes" for row in answers)
    return {
        "h2s_ever_yes": None if not affirmative and "yes" in undated else affirmative,
        "h2s_latest_response": next(iter(values)) if len(values) == 1 else "conflict",
        "h2s_latest_response_date": latest_date,
        "h2s_latest_response_source_id": next(iter(ids)) if len(ids) == 1 else None,
        "h2s_response_status": "answered" if len(values) == 1 else "conflict",
    }


def _chemistry(rows: list[dict], cutoff: date | None) -> dict:
    result = {}
    for analyte in ("H2S", "CO2"):
        key = analyte.lower()
        observations = [row for row in rows if row["analyte"] == analyte and row["fluid_context"] == "produced_gas"]
        dated = [row for row in observations if _as_of(row, cutoff)]
        measured = [row for row in dated if row["evidence_class"] == "measured"]
        if not measured:
            status = "not_measured"
            if dated:
                status = "uncertain"
            elif any(row["evidence_date"] is None for row in observations):
                status = "undated"
            result[f"{key}_measurement_status"] = status
            continue

        latest_date = max(row["evidence_date"] for row in measured)
        latest = [row for row in measured if row["evidence_date"] == latest_date]
        readings = {(row["value"], row["value_high"], row["unit"], row["qualifier"]) for row in latest}
        date_bases = {row["evidence_date_basis"] for row in latest}
        result[f"{key}_date"] = latest_date
        result[f"{key}_date_basis"] = next(iter(date_bases)) if len(date_bases) == 1 else "mixed"
        if len(readings) != 1:
            result[f"{key}_measurement_status"] = "conflict"
            continue
        reading = min(latest, key=lambda row: (str(row["source_id"]), str(row["value_start"])))
        confident = (
            reading["value"] is not None and reading["unit"] is not None
            and reading["qualifier"] == "equal" and not reading["is_uncertain"]
        )
        result[f"{key}_measurement_status"] = "measured" if confident else "uncertain"
        result[f"{key}_value"] = reading["value"] if confident else None
        for field in ("unit", "qualifier", "value_text", "evidence_text", "source_id", "source_table",
                      "source_date", "stated_test_date"):
            result[f"{key}_{field}"] = reading[field]
    return result


def _cost(rows: list[dict], cutoff: date | None, scenario: str) -> dict:
    applicable = [row for row in rows if _as_of(row, cutoff)]
    result = {"abandonment_cost_source": "df_mv_decom_cost_spud_well"}
    if not applicable:
        status = "cutoff_unavailable" if cutoff is None else "undated"
        if cutoff and any(row["evidence_date"] for row in rows):
            status = "after_cutoff"
        return {**result, "abandonment_cost_status": status}

    latest = max(row["evidence_date"] for row in applicable)
    values = {row[scenario] for row in applicable if row["evidence_date"] == latest}
    value = next(iter(values)) if len(values) == 1 else None
    status = "conflict" if len(values) > 1 else "unreported"
    if value is not None and math.isfinite(value) and value > 0:
        status = "estimated"
        result["abandonment_cost_usd"] = value
        result["abandonment_cost_effective_date"] = latest
    return {**result, "abandonment_cost_status": status}


def _complete_row(row: dict, cutoff: date | None, sources: dict) -> None:
    subsea = (row["subsea_completion_type"] or "").casefold()
    if subsea not in _SUBSEA_COMPLETIONS:
        row["zero_activity_months"] = None
        row["zero_activity_status"] = "not_applicable" if subsea else "unknown_completion"
    elif "df_gom_production" not in sources:
        row["zero_activity_status"] = "source_unavailable"

    if "df_gom_production" not in sources:
        row["production_coverage"] = row["monthly_coverage"] = "source_unavailable"
    if "df_bhp_survey" not in sources:
        row["temperature_status"] = row["pressure_status"] = "source_unavailable"
    if not {"df_WAR_main", "raw_war_main_prop"} <= sources.keys():
        row["latest_operation_status"] = "source_unavailable"
    if "workovers" not in sources:
        row["workover_application_status"] = "source_unavailable"

    status = row["reported_status"]
    if (status or "").upper() in ("TEMPORARILY ABANDONED", "TA"):
        status_date = row["reported_status_date"]
        row["temporary_abandonment_date"] = status_date
        if status_date is None:
            row["temporary_abandonment_status"] = "date_not_reported"
        elif cutoff is None:
            row["temporary_abandonment_status"] = "cutoff_unavailable"
        elif status_date > cutoff:
            row["temporary_abandonment_status"] = "status_after_cutoff"
        else:
            row["temporary_abandonment_status"] = "as_of_cutoff"
            row["temporary_abandonment_days"] = (cutoff - status_date).days
    elif status:
        row["temporary_abandonment_status"] = "not_applicable"

    if "chemistry" not in sources:
        row["h2s_measurement_status"] = row["co2_measurement_status"] = "source_unavailable"
    if not set(_APM_SOURCES) <= sources.keys():
        row["h2s_response_status"] = "source_unavailable"
    if "df_mv_decom_cost_spud_well" not in sources:
        row["abandonment_cost_status"] = "source_unavailable"
    survey_status = row.get("survey_metric_status") or "unreported"
    if "df_wellpath_metrics" not in sources:
        survey_status = "source_unavailable"
    casing_status = "reported" if row["casing_diameters_in"] else "unreported"
    if not {"df_WAR_main", "df_mv_war_tubular_summaries"} <= sources.keys():
        casing_status = "source_unavailable"
    row["availability"] = {
        "production": row["production_coverage"], "monthly_production": row["monthly_coverage"],
        "zero_activity": row["zero_activity_status"], "survey": survey_status, "casing": casing_status,
        "operations": row["latest_operation_status"], "h2s_designation": row["h2s_response_status"],
        "workover_applications": row["workover_application_status"],
        "h2s_measurement": row["h2s_measurement_status"], "co2_measurement": row["co2_measurement_status"],
        "temperature": row["temperature_status"], "pressure": row["pressure_status"],
        "temporary_abandonment": row["temporary_abandonment_status"], "abandonment_cost": row["abandonment_cost_status"],
    }


class GulfEngineeringRepository:
    def __init__(self, data_directory: Path):
        self._directory = data_directory
        self.availability = {}


    def filter_options(self) -> dict:
        """Offer the same published Gulf labels before the first map query."""
        path = self._directory / "df_boreholes.parquet"
        if not path.is_file():
            raise FileNotFoundError("The borehole register is unavailable.")
        with duckdb.connect() as connection:
            operators, types = connection.execute("""
                SELECT list(DISTINCT nullif(trim(COMPANY_NAME), '')),
                       list(DISTINCT nullif(trim(UNDWTR_COMP_STUB), ''))
                FROM read_parquet(?) WHERE REGION_CODE = 'G'
            """, [str(path)]).fetchone()
        return {
            "operators": sorted(name or "unknown" for name in operators or []),
            "completion_types": sorted(name or "unknown" for name in types or []),
        }

    def _snapshot(self) -> tuple[str, dict[str, tuple[Path, tuple[int, int]]]]:
        self._check_publication()
        paths = {name: self._directory / f"{name}.parquet" for name in (*_SOURCE_NAMES, *_H2S_EXTRA)}
        paths["pipeline_manifest"] = self._directory / "pipeline_manifest.json"
        published = Sources(self._directory)
        for name in ("chemistry", "workovers"):
            try:
                paths[name] = published.artifact(f"engineering/{name}.parquet", versions=(1,))
                self.availability[name] = "available"
            except ResearchDataError:
                self.availability[name] = "unavailable"
        sources = {name: (path, stamp) for name, path in paths.items() if (stamp := _stamp(path)) is not None}
        self._check_publication()
        version = hashlib.sha256(repr(tuple(sources.items())).encode()).hexdigest()[:20]
        return f"gulf-engineering-v3-{version}", sources

    def _check_publication(self) -> None:
        if any(self._directory.glob(".etl-rollback-*")):
            raise GulfEngineeringVersionChanged("Engineering data is being published. Retry the selection.")

    def add_report_coverage(self, result: dict, name: str) -> None:
        source = f"engineering/{name}.parquet"
        result["provenance"]["datasets"].append(source)
        result["coverage"].append({"source": source, "family": "engineering", "required": False,
                                   "record_count": None, "status": self.availability[name]})

    @property
    def version(self) -> str:
        return self._snapshot()[0]

    def _ensure_version(self, version: str) -> None:
        if self.version != version:
            raise GulfEngineeringVersionChanged("Engineering data changed. Refresh the selection.")

    @staticmethod
    def _context(sources: dict, version: str, requested: str | None, scenario: str) -> tuple[dict, date | None, date | None]:
        if scenario not in _SCENARIOS:
            raise ValueError("Cost scenario must be p50, p70, p90, or deterministic.")
        latest = _latest_month(*sources["df_gom_production"]) if "df_gom_production" in sources else None
        month = _parse_month(requested) if requested is not None else latest
        cutoff = month.replace(day=monthrange(month.year, month.month)[1]) if month else None
        basis = "requested" if requested is not None else "latest_reported" if latest else "unavailable"
        warnings = []
        if latest is None:
            warnings.append("The latest reported production month is unavailable.")
        elif month and month > latest:
            warnings.append("The cutoff is after the latest reported production month.")
        return ({
            "version": version, "cutoff_month": month.isoformat()[:7] if month else None,
            "latest_month": latest.isoformat()[:7] if latest else None, "cutoff_basis": basis,
            "abandonment_cost_scenario": scenario, "units": UNITS, "sources": _METRIC_SOURCES,
            "warnings": warnings, "notes": list(_NOTES),
        }, month, cutoff)

    @staticmethod
    def _setup(connection: duckdb.DuckDBPyConnection, sources: dict, apis: list[str]) -> None:
        connection.execute("CREATE TEMP TABLE selected AS SELECT DISTINCT unnest(?::VARCHAR[]) AS api", [apis])
        connection.execute("""
            CREATE MACRO bsee_date(value) AS coalesce(
                try_cast(value AS DATE),
                try_strptime(split_part(trim(value::VARCHAR), ' ', 1), '%m/%d/%Y')::DATE
            )
        """)
        for name, (path, _) in sources.items():
            if name != "pipeline_manifest":
                source = connection.read_parquet(str(path))
                if name == "df_bhp_survey":
                    source = comparable_bhp(connection, source)
                source.create_view(name)

    @staticmethod
    def _evidence_groups(connection: duckdb.DuckDBPyConnection, sources: dict, warnings: list[str]):
        for kind, required, query in _EVIDENCE_QUERIES:
            if all(name in sources for name in required):
                yield kind, _records(connection, query)
            else:
                missing = ', '.join(name for name in required if name not in sources)
                warnings.append(f"Evidence sources unavailable: {missing}.")

    def h2s(self, apis: list[str], cutoff_month: str | None = None, *, detail=False) -> dict:
        version, sources = self._snapshot()
        context, _, cutoff = self._context(sources, version, cutoff_month, "p50")
        names = (*_H2S_EXTRA, *_APM_SOURCES, "df_WAR_main", "chemistry")
        h2s_sources = {name: sources[name] for name in names if name in sources}
        try:
            with duckdb.connect(config={"threads": 4}) as connection:
                self._setup(connection, h2s_sources, apis)
                result = h2s_history(connection, h2s_sources, cutoff, detail=detail)
        finally:
            self._ensure_version(version)
        return {
            **result, "version": version, "cutoff_month": context["cutoff_month"],
            "latest_month": context["latest_month"], "cutoff_basis": context["cutoff_basis"],
            "warnings": context["warnings"] + result["warnings"], "notes": H2S_NOTES,
        }

    def metrics(self, apis: list[str], cutoff_month: str | None = None, scenario: str = "p50") -> dict:
        version, sources = self._snapshot()
        sources = {name: source for name, source in sources.items() if name not in _H2S_EXTRA}
        response, month, cutoff = self._context(sources, version, cutoff_month, scenario)
        rows = {api: {"api_well_number": api, **_DEFAULTS, "abandonment_cost_scenario": scenario} for api in apis}
        if not rows:
            self._ensure_version(version)
            return {**response, "rows": []}

        queries = [(("df_boreholes",), sql.BOREHOLES), (("df_wellpath_metrics",), sql.SURVEY)]
        if cutoff:
            queries.extend((
                (("df_gom_production",), sql.PRODUCTION),
                (("df_WAR_main", "df_mv_war_tubular_summaries"), sql.CASING),
                (("df_WAR_main", "raw_war_main_prop"), sql.OPERATIONS),
                (("workovers",), sql.PLANNED_WORKOVERS),
                (("df_bhp_survey",), sql.BHP),
            ))
        with duckdb.connect(config={"threads": 4, "preserve_insertion_order": False}) as connection:
            self._setup(connection, sources, list(rows))
            connection.execute("SET VARIABLE month = ?", [month])
            connection.execute("SET VARIABLE cutoff = ?", [cutoff])
            for required, query in queries:
                missing = [source for source in required if source not in sources]
                if missing:
                    response["warnings"].append(f"Unavailable sources: {', '.join(missing)}.")
                    continue
                for values in _records(connection, query):
                    api = values.pop("api")
                    rows[api].update({key: value for key, value in values.items() if value is not None})

            for kind, records in self._evidence_groups(connection, sources, response["warnings"]):
                grouped = defaultdict(list)
                for record in records:
                    grouped[record["api"]].append(record)
                for api, group in grouped.items():
                    if kind == "apm_h2s":
                        rows[api].update(_answers(group, cutoff))
                    elif kind == "chemistry":
                        rows[api].update(_chemistry(group, cutoff))
                    else:
                        rows[api].update(_cost(group, cutoff, scenario))

        for row in rows.values():
            _complete_row(row, cutoff, sources)
        self._ensure_version(version)
        return {**response, "rows": [_json_row(row) for row in rows.values()]}

    def evidence(self, apis: list[str], cutoff_month: str | None = None, scenario: str = "p50") -> dict:
        version, sources = self._snapshot()
        sources = {name: source for name, source in sources.items() if name not in _H2S_EXTRA}
        response, _, cutoff = self._context(sources, version, cutoff_month, scenario)
        rows = []
        if apis:
            with duckdb.connect(config={"threads": 4}) as connection:
                self._setup(connection, sources, apis)
                for kind, records in self._evidence_groups(connection, sources, response["warnings"]):
                    for record in records:
                        record["api_well_number"] = record.pop("api")
                        record["kind"] = kind
                        record["as_of_applicable"] = _as_of(record, cutoff)
                        if kind == "abandonment_cost":
                            record["source_table"] = "df_mv_decom_cost_spud_well"
                            record["unit"] = "USD"
                        elif kind == "apm_h2s":
                            record["source_table"] = "df_apm_question_responses"
                        rows.append(_json_row(record))
        self._ensure_version(version)
        rows.sort(key=lambda row: (
            row["api_well_number"], row["kind"], row["evidence_date"] or "",
            str(row.get("source_id", "")), str(row.get("source_row_id", "")),
            str(row.get("value_start", "")), str(row.get("effective_timestamp", "")),
        ))
        return {**response, "rows": rows}
