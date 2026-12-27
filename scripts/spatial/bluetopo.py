"""Read verified NOAA BlueTopo tiles without mixing NAVD88 and mean sea level."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile
from zlib import error as ZlibError

import numpy as np
import rasterio
from pyproj import CRS, Transformer
from pyproj.exceptions import ProjError

from .raster_cells import pixel_indices, read_cells


URL = "https://www.nauticalcharts.noaa.gov/data/bluetopo_specs.html"
SCHEMA_VERSION = 1
RELEASE_FILE = "release.json"
READ_ERRORS = (OSError, ValueError, ProjError, rasterio.errors.RasterioError)
_LOGGER = logging.getLogger(__name__)

def release_version(release: dict) -> str:
    body = {key: release[key] for key in ("schema_version", "catalog", "bounds", "tiles")}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:24]


def read_release(root: Path, version: str) -> dict:
    """Apply the same manifest checks during sync, rollback and map reads."""
    if not re.fullmatch(r"[0-9a-f]{24}", version):
        raise ValueError("Use a release version printed by sync.")
    release = json.loads((root / "releases" / f"{version}.json").read_text(encoding="utf-8"))
    if (release["schema_version"] != SCHEMA_VERSION or release["version"] != version
            or not release["tiles"] or release_version(release) != version):
        raise ValueError(f"The BlueTopo release {version} failed its version check.")
    return release


@lru_cache(maxsize=4)
def published_release(root: Path, stamp: tuple) -> dict | None:
    """The sync command swaps only the pointer. Readers keep immutable tile paths."""
    try:
        pointer = json.loads((root / RELEASE_FILE).read_text(encoding="utf-8"))
        version = pointer["version"]
        if pointer["schema_version"] != SCHEMA_VERSION or pointer["manifest"] != f"releases/{version}.json":
            return None
        release = read_release(root, version)
        for tile in release["tiles"]:
            for field in ("tiff", "xml"):
                path = Path(tile[field])
                if path.anchor or ".." in path.parts or not (root / path).is_file():
                    return None
        return release
    except (OSError, KeyError, ValueError, TypeError):
        return None


def _contributors(path: Path) -> dict[int, dict]:
    stat = path.stat()
    stamp = stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino
    return _read_contributors(path, stamp)


@lru_cache(maxsize=128)
def _read_contributors(path: Path, stamp: tuple) -> dict[int, dict]:
    try:
        table = ElementTree.parse(path).find("./PAMRasterBand[@band='3']/GDALRasterAttributeTable")
    except ElementTree.ParseError as error:
        raise ValueError(f"Malformed contributor table: {path.name}") from error
    if table is None:
        raise ValueError(f"Missing BlueTopo contributor table: {path.name}")
    fields = [field.findtext("Name", "").lower() for field in table.findall("FieldDefn")]
    if not {"value", "bathy_coverage"}.issubset(fields):
        raise ValueError(f"Missing BlueTopo coverage fields: {path.name}")
    contributors = {}
    for row in table.findall("Row"):
        values = dict(zip(fields, (f.text or "" for f in row.findall("F")), strict=True))
        key = int(values["value"])
        if values["bathy_coverage"] not in ("0", "1") or key in contributors:
            raise ValueError(f"Ambiguous BlueTopo contributor {key}: {path.name}")
        contributors[key] = {
            "coverage": "measured" if values["bathy_coverage"] == "1" else "interpolated",
            **{k: values.get(k) or None for k in (
                "source_survey_id", "source_institution", "survey_date_start", "survey_date_end",
                "license_name", "license_url",
            )},
        }
    if not contributors:
        raise ValueError(f"Empty BlueTopo contributor table: {path.name}")
    return contributors


@lru_cache(maxsize=16)
def _projection(wkt: str) -> Transformer:
    crs = CRS.from_wkt(wkt)
    if not crs.is_projected or not crs.sub_crs_list or crs.sub_crs_list[-1].to_epsg() != 5703:
        raise ValueError("Expected a projected NAVD88 BlueTopo grid")
    return Transformer.from_crs(4326, crs.to_2d(), always_xy=True)


def read_tiles(root: Path, tiles: list[dict], lon, lat, *, details=None, slope=False):
    """Read native cells. Coarse TIFF overviews can drop cells and change contributor IDs."""
    values = np.full(len(lon), np.nan, dtype=np.float32)
    codes = np.zeros(len(lon), dtype=np.uint8)
    failed = False
    if not len(lon):
        return values, codes, failed
    left, bottom, right, top = lon.min(), lat.min(), lon.max(), lat.max()
    for tile in tiles:
        west, south, east, north = tile["bounds"]
        if east < left or west > right or north < bottom or south > top:
            continue
        indices = np.flatnonzero((lon >= west) & (lon <= east) & (lat >= south) & (lat <= north) & (codes != 4))
        if not indices.size:
            continue
        try:
            contributors = _contributors(root / tile["xml"])
            path = root / tile["tiff"]
            with rasterio.open(path, sharing=False, NUM_THREADS="1") as raster:
                if raster.crs is None or raster.count != 3:
                    raise ValueError(f"Invalid BlueTopo bands or CRS: {tile['id']}")
                project = _projection(raster.crs.to_wkt())
                x, y = project.transform(lon[indices].tolist(), lat[indices].tolist())
                rows, cols = pixel_indices(raster, np.asarray(x), np.asarray(y))
                z = read_cells(raster, rows, cols)
                ids = read_cells(raster, rows, cols, 3)
                valid = np.isfinite(z) & np.isfinite(ids)
                if not valid.any():
                    continue
                idx = indices[valid]
                rows, cols, ids = rows[valid], cols[valid], ids[valid]
                keys, inverse = np.unique(ids, return_inverse=True)
                if any(key not in contributors for key in keys):
                    raise ValueError(f"Unrecognized contributor in tile {tile['id']}")
                quality = np.array([4 if contributors[k]["coverage"] == "measured" else 5 for k in keys])[inverse]
                use = (codes[idx] == 0) | (quality == 4)
                if not use.any():
                    continue
                idx = idx[use]
                if details is not None:
                    rows, cols, ids = rows[use], cols[use], ids[use]
                    uncertainty = read_cells(raster, rows, cols, 2)
                    spacing = float(tile["resolution_m"])
                    if slope:
                        neighbors = read_cells(raster, rows[:, None] + [0, 0, -1, 1], cols[:, None] + [-1, 1, 0, 0])
                        delta = np.hypot(neighbors[:, 1] - neighbors[:, 0], neighbors[:, 3] - neighbors[:, 2])
                        slopes = np.degrees(np.arctan(delta / (2 * spacing)))
                    for j, i in enumerate(idx):
                        contributor = int(ids[j])
                        details[i] = {
                            **contributors[contributor], "contributor": contributor, "tile_id": tile["id"],
                            "resolution_m": spacing, "vertical_datum": "NAVD88",
                            "row": int(rows[j]), "col": int(cols[j]),
                            "uncertainty_m": float(uncertainty[j]) if np.isfinite(uncertainty[j]) else None,
                            "slope_deg": float(slopes[j]) if slope and np.isfinite(slopes[j]) else None,
                            "slope_span_m": 2 * spacing if slope and np.isfinite(slopes[j]) else None,
                        }
                values[idx] = z[valid][use]
                codes[idx] = quality[use]
        except READ_ERRORS as error:
            failed = True
            _LOGGER.warning("Cannot read BlueTopo tile %s: %s", tile["id"], error)
    return values, codes, failed
