"""Match field relationships to active lease and fallback block inventories."""

from __future__ import annotations

import csv
from collections import defaultdict

from well_research_current import _resolve_fields
from well_research_sources import Sources


def _text(value):
    return str(value or "").strip().upper()


def _relationship(lease, area, block):
    number = _text(block)
    return _text(lease), _text(area), str(int(number)) if number.isdecimal() else number


def _links(path, fields, bottom_locations):
    links = defaultdict(set)
    appendix = set()
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.reader(handle):
                if len(row) < 4 or (field := _text(row[2])) not in fields:
                    continue
                appendix.add(field)
                key = _relationship(row[3], row[0], row[1])
                if any(key):
                    links[field].add(key)
    for row in bottom_locations:
        field = row["field_code"]
        key = _relationship(row["lease"], row["area"], row["block"])
        if field not in appendix and any(key):
            links[field].add(key)
    return links, appendix


def _inventory(path, active):
    """Only count entries that have usable polygon records. No shapes leave this function."""
    import pyogrio
    import shapely

    layer = "BlockPolygons"
    columns = ["BLOCK_NUMBER", "BLOCK_LAB", "AREA_CODE"]
    if active:
        layers = [name for name, _ in pyogrio.list_layers(path) if name.lower().startswith("al_")]
        if not layers:
            raise ValueError("No active lease layer")
        layer = max(layers)
        columns = ["LEASE_NUMBER", "LEASE_STATUS_CD", "LEASE_EFF_DATE", "LEASE_EXPIR_DATE", "CURRENT_AREA"]
    meta, table = pyogrio.read_arrow(path, layer=layer, columns=columns)
    records = {}
    geometry = meta["geometry_name"]
    shapes = shapely.from_wkb(table[geometry].to_numpy())
    usable = ~(shapely.is_missing(shapes) | shapely.is_empty(shapes))
    for row in table.drop([geometry]).filter(usable).to_pylist():
        if active:
            key = _text(row["LEASE_NUMBER"])
            records[key] = {"lease_number": key, "status": row["LEASE_STATUS_CD"],
                            "effective_date": row["LEASE_EFF_DATE"], "expiration_date": row["LEASE_EXPIR_DATE"],
                            "current_area": row["CURRENT_AREA"]}
        else:
            key = _relationship(None, row["AREA_CODE"], row["BLOCK_NUMBER"])[1:]
            records[key] = {"area_code": key[0], "block_number": key[1], "block_label": row["BLOCK_LAB"]}
    return layer, records


def _match(fields, links, appendix, leases, blocks):
    matches = []
    summaries = []
    used_leases, used_blocks = defaultdict(set), defaultdict(set)
    for field in fields:
        source = "Appendix A" if field in appendix else "Borehole bottom location fallback"
        found, substitutes = set(), set()
        missing = unknown = 0
        for lease, area, number in sorted(links[field]):
            block = area, number
            if leases is not None and lease and lease in leases:
                found.add(lease)
                used_leases[lease].add(field)
                status = "active_lease"
            elif leases is None or blocks is None:
                status = "inventory_unavailable"
                unknown += 1
            elif area and number and block in blocks:
                substitutes.add(block)
                used_blocks[block].add(field)
                status = "fallback_block"
            else:
                missing += 1
                status = "unmapped"
            matches.append({"field_code": field, "relationship_source": source, "lease_number": lease or None,
                            "area_code": area or None, "block_number": number or None, "match": status})
        summaries.append({"field_code": field, "relationship_source": source,
                          "relationship_count": len(links[field]),
                          "active_lease_count": len(found) if leases is not None else None,
                          "fallback_block_count": len(substitutes) if leases is not None and blocks is not None else None,
                          "unmapped_count": missing, "unknown_count": unknown})
    missing = sum(row["unmapped_count"] for row in summaries)
    unknown = sum(row["unknown_count"] for row in summaries)
    return {
        "fields": summaries, "relationships": matches, "relationship_count": len(matches),
        "active_leases": [dict(leases[key], field_codes=sorted(ids)) for key, ids in used_leases.items()],
        "fallback_blocks": [dict(blocks[key], field_codes=sorted(ids)) for key, ids in used_blocks.items()],
        "counts": {"selected_fields": len(fields), "relationships": len(matches),
                   "matched_relationships": len(matches) - unknown - missing,
                   "missing_relationships": missing, "unknown_relationships": unknown,
                   "active_lease_polygons": len(used_leases) if leases is not None else None,
                   "fallback_block_polygons": len(used_blocks) if leases is not None and blocks is not None else None},
    }


def run(args, data_dir, envelope):
    fields, missing = _resolve_fields(data_dir, args.fields)
    if missing or not fields:
        raise ValueError(f"Unknown or ambiguous field selection: {missing}")
    raw = data_dir / "unzipped"
    appendix_file = raw / "appendadelimit" / "appendadelimit.txt"
    bottom = Sources(data_dir)._rows("""
        SELECT DISTINCT trim(FIELD) AS field_code, trim("OPERATOR FIELD") AS name,
               BOTM_LEASE_NUMBER AS lease, BOTM_AREA_CODE AS area, BOTM_BLOCK_NUMBER AS block
        FROM read_parquet(?) WHERE trim(FIELD) IN (SELECT unnest(?))
    """, [str(data_dir / "df_boreholes.parquet"), fields])
    links, appendix = _links(appendix_file, fields, bottom)
    warnings = []
    coverage = {appendix_file.name: {"status": "available" if appendix_file.is_file() else "missing"}}
    if not appendix_file.is_file():
        warnings.append("Appendix A unavailable. Relationships use borehole bottom locations only.")
    inventories = []
    for filename, active in (("ActiveLeasePolygons.gdb", True), ("BlockPolygons.gdb", False)):
        path = raw / filename
        try:
            if not path.is_dir():
                raise FileNotFoundError(filename)
            layer, records = _inventory(path, active)
            coverage[filename] = {"status": "available", "layer": layer, "record_count": len(records)}
            inventories.append(records)
        except (ImportError, RuntimeError, ValueError, OSError) as error:
            warnings.append(f"Inventory unavailable ({filename}): {error}")
            coverage[filename] = {"status": "unavailable"}
            inventories.append(None)
    data = _match(fields, links, appendix, *inventories)
    names = {row["field_code"]: row["name"] for row in bottom if row["name"]}
    for row in data["fields"]:
        row["name"] = names.get(row["field_code"])
        if not row["relationship_count"]:
            warnings.append(f"No lease relationships found for {row['field_code']}.")
    result = envelope("fields.lease-context", {"fields": fields}, data, data_dir=data_dir,
                      datasets=["boreholes", "azimuth"], warnings=warnings,
                      source_family="Field directory, Appendix A, BOEM lease and block inventories",
                      join_identifier="Field code, then active lease number or area and normalized block",
                      units={"current_area": "acres"})
    for name, entry in coverage.items():
        result["provenance"]["datasets"].append(name)
        result["coverage"].append({"source": name, "family": "leases", "required": False,
                                   "record_count": None, **entry})
    return result, 0
