"""Read original BOEM facility locations and preserve the desktop CRS policy."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import duckdb
import numpy as np
from pyproj import CRS
from shapely import from_wkb, get_coordinates, set_coordinates
from shapely.geometry import mapping

from .facilities import _pipeline_parts


def _signature(path: Path) -> tuple:
    if not path.exists():
        return ()
    if path.is_file():
        stat = path.stat()
        return ((path.name, stat.st_mtime_ns, stat.st_size),)
    return tuple(
        (item.relative_to(path).as_posix(), (stat := item.stat()).st_mtime_ns, stat.st_size)
        for item in sorted(path.rglob("*")) if item.is_file()
    )


def _platform_key(row):
    try:
        return int(row["COMPLEX_ID_NUM"]), int(row["STRUCTURE_NUMBER"])
    except (TypeError, ValueError, OverflowError):
        return None


def _is_removal_date(value) -> bool:
    text = str(value or "").strip()
    try:
        if "/" in text:
            datetime.strptime(text, "%m/%d/%Y")
        else:
            date.fromisoformat(text[:10])
    except ValueError:
        return False
    return True


def _convert(geometries, source_crs, coordinates):
    if not source_crs:
        return [None] * len(geometries), None
    crs = CRS.from_user_input(source_crs)
    if crs.to_epsg() in {4326, 4979} or crs.to_authority() == ("OGC", "CRS84"):
        return geometries, "EPSG:4326"
    if crs.to_epsg() != 4267:
        return [None] * len(geometries), None

    operation = coordinates.operation
    vertices, owners = get_coordinates(geometries, return_index=True)
    if not len(vertices):
        return geometries, operation["code"]
    x, y = vertices.T
    lon, lat = coordinates.gulf_gis_to_wgs84(x, y)
    west, south, east, north = operation["gis_published_bounds"]
    supported = np.isfinite(lon) & np.isfinite(lat) & (west <= x) & (x <= east) & (south <= y) & (y <= north)
    rejected = np.zeros(len(geometries), dtype=bool)
    rejected[owners[~supported]] = True
    valid = ~rejected[owners]
    converted = geometries.copy()
    converted[rejected] = None
    return set_coordinates(converted, np.column_stack((lon[valid], lat[valid]))), operation["code"]


class FacilityData:
    def __init__(self, data_dir, layer, path, coordinates):
        self.layer = layer
        self.path = (path or data_dir / "unzipped" / f"{layer}.gdb").expanduser().resolve()
        self.structures = data_dir / "df_gom_structure.parquet"
        self.coordinates = coordinates

    def _require(self):
        if not self.path.is_dir():
            raise FileNotFoundError(f"{self.layer} geodatabase unavailable at {self.path}")
        return self.path

    def facility_geometry_version(self):
        signature = _signature(self._require())
        return signature if self.layer == "Pipelines" else (signature, _signature(self.structures))

    def _features(self, columns, where=None, *, require_supported=False):
        from pyogrio import read_arrow

        path = self._require()
        try:
            metadata, table = read_arrow(path, layer=self.layer, columns=columns, where=where)
        except (ValueError, RuntimeError) as error:
            raise ValueError(f"Cannot read {self.layer} from {path}: {error}") from error
        geometry_name = metadata["geometry_name"]
        original = from_wkb(table[geometry_name].to_numpy())
        geometries, operation = _convert(original, metadata["crs"], self.coordinates)
        if require_supported and any(
            before is not None and after is None for before, after in zip(original, geometries, strict=True)
        ):
            raise ValueError(f"The selected pipeline has vertices outside the supported CRS operation {operation}.")
        shapes = (mapping(g) if g is not None and not g.is_empty else None for g in geometries)
        return operation, zip(table.drop([geometry_name]).to_pylist(), shapes, strict=True)

    def profile_lines(self, segment_number):
        operation, rows = self._features(
            ["SEGMENT_NUM"], where=f"SEGMENT_NUM = {int(segment_number)}", require_supported=True,
        )
        if operation is None:
            raise ValueError("The pipeline source CRS is unsupported for quantitative profile sampling.")
        lines = []
        for _, geometry in rows:
            lines.extend([list(map(tuple, part.tolist())) for part in _pipeline_parts(geometry)])
        if not lines:
            raise LookupError(f"No pipeline locations for segment {segment_number}.")
        return lines, operation

    def facility_geometry(self):
        if self.layer == "Pipelines":
            operation, rows = self._features(["SEGMENT_NUM", "SDE_COMPANY_DESG", "STATUS_CODE", "PROD_CODE"])
            return operation, [
                {
                    "segment_number": row["SEGMENT_NUM"], "company": row.get("SDE_COMPANY_DESG"),
                    "status": row.get("STATUS_CODE"), "product": row.get("PROD_CODE"),
                    "geometry": geometry,
                }
                for row, geometry in rows if row.get("SEGMENT_NUM") is not None
            ]

        removed = set()
        if self.structures.is_file():
            with duckdb.connect() as connection:
                rows = connection.execute(
                    """SELECT TRY_CAST(COMPLEX_ID_NUM AS BIGINT), TRY_CAST(STRUCTURE_NUMBER AS BIGINT),
                              REMOVAL_DATE
                       FROM read_parquet(?) WHERE REMOVAL_DATE IS NOT NULL""", [str(self.structures)],
                ).fetchall()
            removed = {(int(c), int(s)) for c, s, value in rows if c is not None and s is not None and _is_removal_date(value)}
        operation, rows = self._features(["COMPLEX_ID_NUM", "STRUCTURE_NUMBER", "STRUCTURE_NAME", "REMOVAL_DATE"])
        records = []
        for row, geometry in rows:
            key = _platform_key(row)
            if key is None:
                continue
            name = str(row.get("STRUCTURE_NAME") or "").strip()
            records.append({
                "complex_id": key[0], "structure_number": key[1],
                "name": name if name and name.casefold() not in {"nan", "<na>", "none"} else None,
                "status": "removed" if row.get("REMOVAL_DATE") or key in removed else "active",
                "geometry": geometry,
            })
        return operation, records
