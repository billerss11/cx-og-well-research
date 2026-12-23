"""Read published engineering reports from the configured CX data folder."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import duckdb

from well_research_current import ResearchDataError, publication_metadata


REPORT_ORDER = {
    "well-tests": "test_date DESC NULLS LAST",
    "sands": "api, interval_code, sand_id",
    "chemistry": "source_date DESC NULLS LAST",
}

REPORT_UNITS = {
    "well-tests": {
        "test_hours": "hours", "oil_bbl_per_day": "bbl/day",
        "gas_mcf_per_day": "Mcf/day", "water_bbl_per_day": "bbl/day",
        "flowing_tubing_pressure": "psi", "shut_in_pressure": "psi",
        "casing_line_pressure": "psi", "gas_oil_ratio": "as reported",
        "oil_api_gravity": "°API", "atlas_oil_api_gravity": "°API",
        "gas_specific_gravity": "relative to air", "atlas_gas_specific_gravity": "relative to air",
    },
    "sands": {
        "sand_tvdss_ft": "ft", "net_thickness_ft": "ft", "permeability_md": "mD",
        "porosity_pct": "%", "water_saturation_pct": "%", "initial_pressure_psi": "psi",
        "initial_temperature_f": "°F", "pressure_gradient_psi_ft": "psi/ft",
        "temperature_gradient_f_100ft": "°F/100 ft", "solution_gor_scf_stb": "scf/stb",
        "atlas_gor": "Mcf/bbl", "oil_api_gravity": "°API", "gas_specific_gravity": "relative to air",
        "initial_gas_fvf": "scf/cf", "initial_oil_fvf": "bbl/stb",
    },
    "chemistry": {"value": "unit on each row", "value_high": "unit on each row"},
}


def _published_report(data_dir: Path, topic: str) -> Path:
    """Follow the current release pointer and reject stale or unlisted reports."""
    root = (data_dir / "app_ready").resolve()
    name = f"engineering/{topic.replace('-', '_')}.parquet"
    try:
        pointer = json.loads((root / "current.json").read_bytes())
        version = (root / pointer["version_dir"]).resolve()
        if not version.is_relative_to(root) or pointer["schema_version"] != 1:
            raise ValueError("invalid release pointer")
        raw = (version / "manifest.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != pointer["manifest_sha256"]:
            raise ValueError("release manifest differs from the current pointer")
        manifest = json.loads(raw)
        pipeline = (data_dir / "pipeline_manifest.json").read_bytes()
        publication_metadata(pipeline)
        if manifest["schema_version"] != 1 or (
            manifest["source_pipeline_manifest"]["sha256"] != hashlib.sha256(pipeline).hexdigest()
        ):
            raise ValueError("report and CX data releases do not match")
        entry = next((item for item in manifest["outputs"] if item["file"] == name), None)
        if not entry or entry.get("definition_version", 1) != 1:
            raise ValueError("report is absent or its definition is unsupported")
        path = (version / name).resolve()
        if not path.is_relative_to(version) or path.stat().st_size != entry["bytes"]:
            raise ValueError("invalid report location or size")
        if "sha256" in entry:
            digest = hashlib.sha256()
            with path.open("rb") as report:
                for block in iter(lambda: report.read(1024 * 1024), b""):
                    digest.update(block)
            if digest.hexdigest() != entry["sha256"]:
                raise ValueError("report contents differ from the published version")
        return path
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        raise ResearchDataError(f"Published {name} unavailable: {error}") from error


def engineering_report(
    data_dir: Path, topic: str, filters: dict[str, str], page: int, page_size: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    order = REPORT_ORDER[topic]
    path = _published_report(data_dir, topic)
    conditions = []
    values = []
    for column in ("api", "field", "lease", "interval_code", "analyte"):
        if column in filters:
            conditions.append(f'upper(trim("{column}")) = upper(?)')
            values.append(filters[column].strip())
    where = " AND ".join(conditions) or "TRUE"
    try:
        with duckdb.connect() as connection:
            connection.read_parquet(str(path), file_row_number=True).create_view("report")
            count, matches = connection.execute(
                f"SELECT count(*), count(*) FILTER (WHERE {where}) FROM report", values
            ).fetchone()
            result = connection.execute(
                f"""SELECT * EXCLUDE (file_row_number) FROM report WHERE {where}
                    ORDER BY {order}, file_row_number LIMIT ? OFFSET ?""",
                [*values, page_size, (page - 1) * page_size],
            )
            columns = [column[0] for column in result.description]
            rows = [dict(zip(columns, row)) for row in result.fetchall()]
    except duckdb.Error as error:
        raise ResearchDataError(f"Cannot read {path.name}: {error}") from error
    coverage = {
        "source": path.relative_to(data_dir).as_posix(), "family": "engineering",
        "record_count": count, "status": "available", "required": True,
    }
    return {"rows": rows, "page": page, "page_size": page_size, "total_count": matches}, coverage
