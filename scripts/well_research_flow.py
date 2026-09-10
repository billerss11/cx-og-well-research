"""Standalone lease-level context from BSEE MCP production-flow tables."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import duckdb


CORE_FILES = {
    "lease_units": "df_mcp_flow_lease_units.parquet",
    "measurement_locations": "df_mcp_flow_measurement_locations.parquet",
}
ENRICHMENT_FILES = {
    "area_blocks": "df_mcp_flow_area_blocks.parquet",
    "lease_operators": "df_mcp_flow_lease_operators.parquet",
    "systems": "df_mcp_flow_systems.parquet",
}
ASSOCIATION_LIMIT = (
    "Reported lease associations only; they do not establish physical connectivity "
    "or flow direction."
)


def _clean(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    return value


def _normalized_lease(value: object) -> str | None:
    text = str(value or "").strip().upper()
    return None if not text or text in {"NAN", "<NA>", "NONE"} else text


def _sql_path(path: Path) -> str:
    return path.as_posix().replace("'", "''")


def _rows(sql: str, parameters: Iterable[object] = ()) -> list[dict[str, Any]]:
    with duckdb.connect(database=":memory:") as connection:
        result = connection.execute(sql, list(parameters))
        columns = [column[0] for column in result.description]
        return [
            {column: _clean(value) for column, value in zip(columns, row)}
            for row in result.fetchall()
        ]


def _where(values: list[str]) -> str:
    return ", ".join("?" for _value in values)


def _datasets(data_dir: Path) -> tuple[dict[str, Path | None], list[str]]:
    paths: dict[str, Path | None] = {}
    warnings: list[str] = []
    for key, filename in {**CORE_FILES, **ENRICHMENT_FILES}.items():
        path = data_dir / filename
        paths[key] = path if path.is_file() else None
        if not path.is_file():
            kind = "core" if key in CORE_FILES else "optional"
            warnings.append(f"Missing {kind} dataset: {filename}")
    return paths, warnings


def flow_context(
    data_dir: Path,
    lease_numbers: Iterable[object],
) -> tuple[dict[str, Any] | None, dict[str, Any], list[str]]:
    """Return MCP flow context, coverage, and warnings for exact normalized leases."""

    try:
        return _flow_context(Path(data_dir), lease_numbers)
    except (duckdb.Error, OSError) as error:
        warning = f"MCP production-flow context could not be read: {error}"
        return None, {
            "source": "MCP Production Flow",
            "record_count": None,
            "earliest_date": None,
            "latest_date": None,
            "status": "missing",
            "warning": warning,
        }, [warning]


def _flow_context(
    data_dir: Path,
    lease_numbers: Iterable[object],
) -> tuple[dict[str, Any] | None, dict[str, Any], list[str]]:
    leases = list(
        dict.fromkeys(
            lease
            for value in lease_numbers
            if (lease := _normalized_lease(value)) is not None
        )
    )
    paths, dataset_warnings = _datasets(data_dir)
    missing_core = [key for key in CORE_FILES if paths[key] is None]
    if missing_core:
        missing_names = [CORE_FILES[key] for key in missing_core]
        warning = (
            "MCP production-flow context is unavailable because core datasets are "
            f"missing: {', '.join(missing_names)}."
        )
        return None, {
            "source": "MCP Production Flow",
            "record_count": None,
            "earliest_date": None,
            "latest_date": None,
            "status": "missing",
            "warning": warning,
        }, [warning, *dataset_warnings]

    missing_enrichment = [key for key in ENRICHMENT_FILES if paths[key] is None]
    partial_warning = (
        "MCP flow enrichment is incomplete; missing optional datasets: "
        + ", ".join(ENRICHMENT_FILES[key] for key in missing_enrichment)
        if missing_enrichment
        else None
    )
    warnings = [*([partial_warning] if partial_warning else []), *dataset_warnings]
    if not leases:
        return {
            "match_basis": "normalized_lease_number",
            "relationship_scope": ASSOCIATION_LIMIT,
            "leases": [],
        }, {
            "source": "MCP Production Flow",
            "record_count": 0,
            "earliest_date": None,
            "latest_date": None,
            "status": "partial" if missing_enrichment else "available",
            "warning": partial_warning,
        }, warnings

    placeholders = _where(leases)
    lease_units = _rows(
        f"""
        SELECT *
        FROM read_parquet('{_sql_path(paths['lease_units'])}')
        WHERE UPPER(TRIM(lease_unit_number)) IN ({placeholders})
        ORDER BY UPPER(TRIM(lease_unit_number)), source_row_number
        """,
        leases,
    )
    measurement_ids = list(
        dict.fromkeys(
            str(row["measurement_location_id"])
            for row in lease_units
            if row.get("measurement_location_id") is not None
        )
    )
    measurements: list[dict[str, Any]] = []
    if measurement_ids:
        measurement_placeholders = _where(measurement_ids)
        measurements = _rows(
            f"""
            SELECT *
            FROM read_parquet('{_sql_path(paths['measurement_locations'])}')
            WHERE TRIM(measurement_location_id) IN ({measurement_placeholders})
            ORDER BY source_row_number
            """,
            measurement_ids,
        )
    measurement_by_id = {
        str(row["measurement_location_id"]): row for row in measurements
    }

    area_rows: list[dict[str, Any]] = []
    if paths["area_blocks"] is not None:
        area_rows = _rows(
            f"""
            SELECT *
            FROM read_parquet('{_sql_path(paths['area_blocks'])}')
            WHERE UPPER(TRIM(lease_number)) IN ({placeholders})
            ORDER BY UPPER(TRIM(lease_number)), area_code, block_number,
                     source_row_number
            """,
            leases,
        )
    operator_rows: list[dict[str, Any]] = []
    if paths["lease_operators"] is not None:
        operator_rows = _rows(
            f"""
            SELECT *
            FROM read_parquet('{_sql_path(paths['lease_operators'])}')
            WHERE UPPER(TRIM(lease_number)) IN ({placeholders})
            ORDER BY UPPER(TRIM(lease_number)), operator_number, operator_name,
                     source_row_number
            """,
            leases,
        )

    system_numbers = list(
        dict.fromkeys(
            str(
                measurement_by_id.get(
                    str(row.get("measurement_location_id")), {}
                ).get("commingling_system_number")
                or row.get("commingling_system_number")
            )
            for row in lease_units
            if (
                measurement_by_id.get(
                    str(row.get("measurement_location_id")), {}
                ).get("commingling_system_number")
                or row.get("commingling_system_number")
            )
            is not None
        )
    )
    system_rows: list[dict[str, Any]] = []
    if paths["systems"] is not None and system_numbers:
        system_placeholders = _where(system_numbers)
        system_rows = _rows(
            f"""
            SELECT *
            FROM read_parquet('{_sql_path(paths['systems'])}')
            WHERE TRIM(commingling_system_number) IN ({system_placeholders})
            ORDER BY commingling_system_number, source_row_number
            """,
            system_numbers,
        )
    system_by_number = {
        str(row["commingling_system_number"]): row for row in system_rows
    }

    area_by_lease: dict[str, list[dict[str, Any]]] = {}
    area_seen: dict[str, set[tuple[Any, ...]]] = {}
    for row in area_rows:
        lease = _normalized_lease(row.get("lease_number"))
        if lease is None:
            continue
        key = (row.get("area_code"), row.get("block_number"))
        if key in area_seen.setdefault(lease, set()):
            continue
        area_seen[lease].add(key)
        area_by_lease.setdefault(lease, []).append(
            {"area_code": key[0], "block_number": key[1]}
        )

    operators_by_lease: dict[str, list[dict[str, Any]]] = {}
    operator_seen: dict[str, set[tuple[Any, ...]]] = {}
    for row in operator_rows:
        lease = _normalized_lease(row.get("lease_number"))
        if lease is None:
            continue
        key = (row.get("operator_number"), row.get("operator_name"))
        if key in operator_seen.setdefault(lease, set()):
            continue
        operator_seen[lease].add(key)
        operators_by_lease.setdefault(lease, []).append(
            {"operator_number": key[0], "operator_name": key[1]}
        )

    units_by_lease: dict[str, list[dict[str, Any]]] = {}
    for row in lease_units:
        lease = _normalized_lease(row.get("lease_unit_number"))
        if lease is not None:
            units_by_lease.setdefault(lease, []).append(row)

    contexts: list[dict[str, Any]] = []
    all_dates: list[str] = []
    for lease in leases:
        unit_rows = units_by_lease.get(lease, [])
        if not unit_rows:
            continue
        grouped: dict[str | None, list[dict[str, Any]]] = {}
        measurement_id_set: set[str] = set()
        status_counts: dict[str, int] = {}
        for unit in unit_rows:
            measurement_id = unit.get("measurement_location_id")
            measurement = (
                measurement_by_id.get(str(measurement_id))
                if measurement_id is not None
                else None
            )
            if measurement is not None and measurement_id is not None:
                measurement_id_set.add(str(measurement_id))
            status = (
                str(measurement.get("fmp_status_code"))
                if measurement and measurement.get("fmp_status_code") is not None
                else "unknown"
            )
            status_counts[status] = status_counts.get(status, 0) + 1
            system_number = (
                measurement.get("commingling_system_number")
                if measurement
                else None
            ) or unit.get("commingling_system_number")
            association = {
                "source_row_number": unit.get("source_row_number"),
                "commingling_status_code": unit.get("commingling_status_code"),
                "commingling_approval_date": unit.get("commingling_approval_date"),
                "commingling_status_date": unit.get("commingling_status_date"),
                "approval_lease_unit_id": unit.get("approval_lease_unit_id"),
                "measurement_location": (
                    {
                        key: measurement.get(key)
                        for key in (
                            "measurement_location_id",
                            "fmp_number",
                            "fmp_sub_location_code",
                            "fmp_location_name",
                            "fmp_name",
                            "fmp_status_code",
                            "fmp_status_effective_date",
                            "fmp_approval_date",
                            "company_number",
                            "commingling_system_number",
                            "output_measurement_location_id",
                            "sales_measurement_location_id",
                            "commingling_product_code",
                            "state_production_flag",
                            "fmp_measurement_type_code",
                            "operator_name",
                        )
                    }
                    if measurement
                    else None
                ),
            }
            grouped.setdefault(
                str(system_number) if system_number is not None else None, []
            ).append(association)
            for value in (
                association["commingling_approval_date"],
                association["commingling_status_date"],
                measurement.get("fmp_status_effective_date") if measurement else None,
                measurement.get("fmp_approval_date") if measurement else None,
            ):
                if value:
                    all_dates.append(str(value)[:10])

        systems = []
        for system_number in sorted(
            grouped, key=lambda value: (value is None, value or "")
        ):
            metadata = system_by_number.get(system_number or "", {})
            systems.append(
                {
                    "commingling_system_number": system_number,
                    "commingling_system_type_code": metadata.get(
                        "commingling_system_type_code"
                    ),
                    "system_name": metadata.get("system_name"),
                    "system_location": metadata.get("system_location"),
                    "system_operator_number": metadata.get("system_operator_number"),
                    "operator_name": metadata.get("operator_name"),
                    "associations": grouped[system_number],
                }
            )
        operators = operators_by_lease.get(lease, [])
        contexts.append(
            {
                "lease_number": lease,
                "area_blocks": area_by_lease.get(lease, []),
                "operators": operators,
                "counts": {
                    "association_records": len(unit_rows),
                    "measurement_locations": len(measurement_id_set),
                    "systems": len(
                        [number for number in grouped if number is not None]
                    ),
                    "operators": len(operators),
                    "fmp_statuses": dict(sorted(status_counts.items())),
                },
                "systems": systems,
            }
        )

    coverage = {
        "source": "MCP Production Flow",
        "record_count": len(lease_units),
        "earliest_date": min(all_dates) if all_dates else None,
        "latest_date": max(all_dates) if all_dates else None,
        "status": "partial" if missing_enrichment else "available",
        "warning": partial_warning,
    }
    return {
        "match_basis": "normalized_lease_number",
        "relationship_scope": ASSOCIATION_LIMIT,
        "leases": contexts,
    }, coverage, warnings
