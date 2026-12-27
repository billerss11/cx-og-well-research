"""Local BOEM, GEBCO and optional BlueTopo elevation sampling in WGS84."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore, Lock
from typing import NamedTuple

import numpy as np
import rasterio
from pyproj import CRS, Geod, Transformer
from pyproj.enums import TransformDirection
from pyproj.exceptions import ProjError
from rasterio.errors import CRSError as RasterCRSError

from . import bluetopo
from .raster_cells import FLOAT32_MIN, pixel_indices, read_cells
from .coordinates import GulfCoordinates, _GRID_NAME


RELEASE_FILE = "release.json"
BOEM_INPUTS = {
    "boem_east": ("BOEM_Bathymetry_East_meters_tiff.zip", "BOEMbathyE_m.tif"),
    "boem_west": ("BOEM_Bathymetry_West_meters_tiff.zip", "BOEMbathyW_m.tif"),
}
_SOURCES = {
    "boem_east": (1, 7, 14),
    "boem_west": (2, 7, 14),
    "gebco": (3, 0, 10),
}
_SELECTIONS = {
    "auto": tuple(_SOURCES), "boem": tuple(BOEM_INPUTS), "gebco": ("gebco",),
    "bluetopo": (), "bluetopo_auto": tuple(_SOURCES),
}
_BLUE_SOURCES = ("bluetopo", "bluetopo_interpolated")
_VDATUM_NAME = "NOAA_VDatum_4_9_Gulf.tif"
_VDATUM_SHA256 = "5a15a28d780a887084b1ae307307978f53128341265309575314641473dd13af"
_GEOD = Geod(ellps="WGS84")
_BOEM_URL = "https://www.boem.gov/oil-gas-energy/mapping-and-data/map-gallery/northern-goa-deepwater-bathymetry-grid-3d-seismic"
_GEBCO_URL = "https://www.gebco.net/data-products-gridded-bathymetry-data/gebco2025-grid"
_BOEM_LABELS = {"boem_east": "BOEM East", "boem_west": "BOEM West"}
_REBUILD_BOEM = "Rebuild the BOEM bathymetry release."


class _SourceFile(NamedTuple):
    path: Path | None = None
    stamp: tuple | None = None
    provenance: dict | None = None
    warning: str | None = None


class RasterFormatError(ValueError):
    """The published raster does not have the required CRS or band structure."""


def boem_grid_crs(raster) -> CRS:
    """Verify the BOEM grid format shared by the builder and reader."""
    crs = CRS.from_wkt(raster.crs.to_wkt()) if raster.crs is not None else None
    nad27 = CRS.from_epsg(4267)
    if (
        raster.count != 1 or crs is None or not crs.is_projected or crs.geodetic_crs is None
        or not crs.geodetic_crs.equals(nad27, ignore_axis_order=True)
    ):
        raise RasterFormatError(f"Expected a single-band projected NAD27 BOEM grid: {raster.name}")
    return crs


def _file_stamp(path: Path | None) -> tuple | None:
    if path is None:
        return None
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino


@lru_cache(maxsize=8)
def _published_sources(path: Path, stamp: tuple) -> dict | None:
    try:
        with path.open(encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    sources = manifest.get("sources") if isinstance(manifest, dict) else None
    return sources if isinstance(sources, dict) else None


@dataclass(frozen=True)
class _Raster:
    path: Path
    bounds: tuple[float, float, float, float]
    crs: CRS
    pixel_width: float
    pixel_height: float
    projection: Transformer | None
    coordinates: GulfCoordinates
    dataset_name: str | None
    published_date: str | None
    license: str | None

    def native(self, longitude: np.ndarray, latitude: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        if self.projection is None:
            return longitude, latitude
        lon, lat = self.coordinates.wgs84_to_gulf_gis(longitude, latitude)
        x = np.full(lon.shape, np.nan)
        y = np.full(lat.shape, np.nan)
        valid = np.flatnonzero(np.isfinite(lon) & np.isfinite(lat))
        if valid.size == 1:
            index = valid[0]
            x[index], y[index] = self.projection.transform(float(lon[index]), float(lat[index]))
        elif valid.size:
            x[valid], y[valid] = self.projection.transform(lon[valid], lat[valid])
        return x, y

    def wgs84(self, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        if self.projection is None:
            return x, y
        lon, lat = self.projection.transform(x, y, direction=TransformDirection.INVERSE)
        return self.coordinates.gulf_gis_to_wgs84(lon, lat)

    @property
    def cell_size_m(self) -> float | None:
        if self.projection is not None:
            return self.pixel_width * self.crs.axis_info[0].unit_conversion_factor
        return None


def _describe(path: Path, boem: bool, coordinates: GulfCoordinates) -> _Raster:
    with rasterio.open(path) as raster:
        left, bottom, right, top = raster.bounds
        tags = raster.tags()
        if boem:
            crs = boem_grid_crs(raster)
            projection = Transformer.from_crs(4267, crs, always_xy=True)
            x = np.linspace(left, right, 65)
            y = np.linspace(bottom, top, 65)
            lon, lat = projection.transform(
                np.r_[x, x, np.full(65, left), np.full(65, right)],
                np.r_[np.full(65, bottom), np.full(65, top), y, y],
                direction=TransformDirection.INVERSE,
            )
            # The catalog describes the full raster footprint, including blank margins.
            transformed_lon, transformed_lat = coordinates.gulf_gis_to_wgs84(lon, lat)
            lon = np.where(np.isfinite(transformed_lon), transformed_lon, lon)
            lat = np.where(np.isfinite(transformed_lat), transformed_lat, lat)
            bounds = tuple(map(float, (lon.min(), lat.min(), lon.max(), lat.max())))
        else:
            if raster.crs is None:
                raise RasterFormatError(f"Bathymetry CRS is missing: {path.name}")
            crs = CRS.from_wkt(raster.crs.to_wkt())
            if not crs.equals(CRS.from_epsg(4326), ignore_axis_order=True):
                raise RasterFormatError(f"Expected a WGS84 GEBCO grid: {path.name}")
            projection = None
            bounds = left, bottom, right, top
        return _Raster(
            path, bounds, crs, abs(raster.transform.a), abs(raster.transform.e),
            projection, coordinates, tags.get("NC_GLOBAL#title"),
            tags.get("NC_GLOBAL#date_created"), tags.get("NC_GLOBAL#license"),
        )


@lru_cache(maxsize=12)
def _describe_layer(path: Path, stamp: tuple, boem: bool, coordinates: GulfCoordinates) -> _Raster | None:
    try:
        return _describe(path, boem, coordinates)
    except (OSError, RasterFormatError, ProjError, RasterCRSError):
        return None


def _display_cells(raster, x: np.ndarray, y: np.ndarray, *, require_all: bool = False) -> np.ndarray:
    """Interpolate display values within one source, gated by its containing pixel."""
    col, row = (~raster.transform) * (x, y)
    inside = (0 <= col) & (col < raster.width) & (0 <= row) & (row < raster.height)
    sampled = np.full(row.shape, np.nan, dtype=np.float32)
    if not np.any(inside):
        return sampled
    col, row = col[inside], row[inside]
    left = np.floor(col - .5).astype(np.int64)
    top = np.floor(row - .5).astype(np.int64)
    east = (col - .5 - left).astype(np.float32)
    south = (row - .5 - top).astype(np.float32)
    neighbors = read_cells(
        raster, top[:, None] + [0, 0, 1, 1], left[:, None] + [0, 1, 0, 1],
    )
    containing = 2 * (row.astype(np.int64) - top) + col.astype(np.int64) - left
    valid = np.isfinite(neighbors[np.arange(row.size), containing])
    weights = np.column_stack((
        (1 - east) * (1 - south), east * (1 - south), (1 - east) * south, east * south,
    ))
    missing = ~np.isfinite(neighbors)
    if require_all:
        valid &= ~missing.any(axis=1)
    weights[missing] = 0
    neighbors[missing] = 0
    totals = (neighbors * weights).sum(axis=1)
    weights_sum = weights.sum(axis=1)
    interpolated = np.full(row.shape, np.nan, dtype=np.float32)
    np.divide(totals, weights_sum, where=valid, out=interpolated)
    sampled[inside] = interpolated
    return sampled


def vdatum_offsets(vdatum_grid: Path, longitude: np.ndarray, latitude: np.ndarray) -> np.ndarray | None:
    """LMSL height of zero NAVD88 in metres. Never interpolate across a coverage edge."""
    try:
        data = vdatum_grid.read_bytes()
        if hashlib.sha256(data).hexdigest() != _VDATUM_SHA256:
            return None
        with rasterio.io.MemoryFile(data) as file, file.open() as raster:
            return _display_cells(raster, longitude, latitude, require_all=True) / 1000
    except (OSError, rasterio.errors.RasterioError):
        return None


def _slope(layer: _Raster, raster, row: np.ndarray, col: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    rows = row[:, None] + np.array([0, 0, -1, 1])
    cols = col[:, None] + np.array([-1, 1, 0, 0])
    neighbours = read_cells(raster, rows, cols)
    x, y = raster.transform * (cols + .5, rows + .5)
    lon, lat = layer.wgs84(x, y)
    _, _, distances = _GEOD.inv(
        lon[:, ::2].ravel(), lat[:, ::2].ravel(), lon[:, 1::2].ravel(), lat[:, 1::2].ravel(),
    )
    east_west, north_south = distances.reshape(-1, 2).T
    keep = np.isfinite(neighbours).all(axis=1) & (east_west > 0) & (north_south > 0)
    with np.errstate(divide="ignore", invalid="ignore"):
        gradient = np.hypot(
            (neighbours[:, 1] - neighbours[:, 0]) / east_west,
            (neighbours[:, 3] - neighbours[:, 2]) / north_south,
        )
    return np.where(keep, np.rad2deg(np.arctan(gradient)), np.nan), np.where(
        keep, np.maximum(east_west, north_south), np.nan,
    )


class Bathymetry:
    def __init__(self, gebco_path: Path, boem_dir: Path, blue_dir: Path, coordinates: GulfCoordinates, vdatum_grid: Path):
        self.gebco_path = gebco_path
        self.boem_dir = boem_dir
        self.blue_dir = blue_dir
        self.coordinates = coordinates
        self.vdatum_grid = vdatum_grid
        self._read_slots = BoundedSemaphore(4)
        self._warning_lock = Lock()
        self._read_errors: dict[str, tuple[Path | None, tuple | None]] = {}

    def _files(self, *, include_boem: bool = True) -> dict[str, _SourceFile]:
        try:
            files = {"gebco": _SourceFile(self.gebco_path, _file_stamp(self.gebco_path))}
        except OSError:
            files = {"gebco": _SourceFile(warning="GEBCO raster is inaccessible.")}
        if self.boem_dir is None or not include_boem:
            return files

        manifest = self.boem_dir / RELEASE_FILE
        try:
            stamp = _file_stamp(manifest)
        except OSError:
            entries = None
        else:
            if stamp is None:
                return files
            entries = _published_sources(manifest, stamp)
        for source_id in BOEM_INPUTS:
            label = _BOEM_LABELS[source_id]
            if entries is None:
                files[source_id] = _SourceFile(warning=f"BOEM release manifest is unreadable. {_REBUILD_BOEM}")
                continue
            entry = entries.get(source_id)
            name = entry.get("raster") if isinstance(entry, dict) else None
            if (
                not isinstance(name, str) or "\0" in name or Path(name).name != name
                or Path(name).suffix.lower() not in {".tif", ".tiff"}
            ):
                files[source_id] = _SourceFile(warning=f"{label} has no valid raster entry. {_REBUILD_BOEM}")
                continue
            path = self.boem_dir / name
            try:
                stamp = _file_stamp(path)
            except OSError:
                stamp = None
            warning = None if stamp is not None else f"{label} raster is missing or inaccessible. {_REBUILD_BOEM}"
            files[source_id] = _SourceFile(path, stamp, entry, warning)
        return files

    def _layer(self, source_id: str, file: _SourceFile) -> _Raster | None:
        if file.path is None or file.stamp is None:
            return None
        return _describe_layer(file.path, file.stamp, source_id in BOEM_INPUTS, self.coordinates)

    def _source_warning(self, source_id: str, file: _SourceFile, raster: _Raster | None) -> str | None:
        if file.warning:
            return file.warning
        if file.stamp is None:
            return None
        label = _BOEM_LABELS.get(source_id, "GEBCO")
        remedy = _REBUILD_BOEM if source_id in BOEM_INPUTS else "Check the GEBCO raster."
        if raster is None:
            return f"{label} raster could not be opened or validated. {remedy}"
        with self._warning_lock:
            failed_read = self._read_errors.get(source_id) == (file.path, file.stamp)
        if failed_read:
            return f"Some {label} elevation data could not be read. {remedy}"
        return None

    def _blue_stamp(self) -> tuple | None:
        try:
            return _file_stamp(self.blue_dir / bluetopo.RELEASE_FILE) if self.blue_dir else None
        except OSError:
            return ("unreadable",)

    def _blue_status(self) -> tuple[dict | None, str | None]:
        stamp = self._blue_stamp()
        release = bluetopo.published_release(self.blue_dir, stamp) if stamp else None
        if not release:
            return None, "No valid local BlueTopo release. Check the regional sync."
        with self._warning_lock:
            if self._read_errors.get("bluetopo") == (self.blue_dir, stamp):
                return release, "Some BlueTopo tiles could not be read. Verify the regional sync."
        return release, None

    def source_warnings(self, source: str = "auto") -> list[str]:
        warnings = []
        if source.startswith("bluetopo"):
            _, warning = self._blue_status()
            if warning:
                warnings.append(warning)
            if source == "bluetopo":
                return warnings
        files = self._files(include_boem=source != "gebco")
        for source_id in _SELECTIONS[source]:
            file = files.get(source_id, _SourceFile())
            warning = self._source_warning(source_id, file, self._layer(source_id, file))
            if warning and warning not in warnings:
                warnings.append(warning)
        return warnings

    @property
    def version(self) -> str:
        files = self._files()
        stamp = self._blue_stamp()
        if stamp:
            files["bluetopo"] = _SourceFile(self.blue_dir / bluetopo.RELEASE_FILE, stamp)
            try:
                files["vdatum"] = _SourceFile(self.vdatum_grid, _file_stamp(self.vdatum_grid))
            except OSError:
                files["vdatum"] = _SourceFile()
        release = json.dumps(files, default=str, sort_keys=True)
        digest = hashlib.sha256(release.encode("utf-8")).hexdigest()[:16]
        return f"bathymetry-v2-{self.coordinates.version}-{digest}"

    def sources(self) -> list[dict]:
        files = self._files()
        sources = []
        for source_id, (code, _, _) in _SOURCES.items():
            boem = source_id in BOEM_INPUTS
            file = files.get(source_id, _SourceFile())
            raster = self._layer(source_id, file)
            sources.append({
                "id": source_id,
                "code": code,
                "available": raster is not None,
                "warning": self._source_warning(source_id, file, raster),
                "bounds": list(raster.bounds) if raster else None,
                "attribution": "BOEM Northern Gulf Deepwater Bathymetry" if boem else "GEBCO 2025",
                "source_url": _BOEM_URL if boem else _GEBCO_URL,
                "dataset_name": raster.dataset_name if raster else None,
                "vertical_datum": "Mean sea level",
                "vertical_datum_basis": "nominal" if boem else "assumed",
                "vertical_datum_source": (
                    _BOEM_URL if boem else "https://essd.copernicus.org/articles/17/1835/2025/#section3.7"
                ),
                "vertical_unit": "m",
                "vertical_positive": "up",
                "horizontal_crs": raster.crs.name if raster else None,
                "horizontal_operation": self.coordinates.operation["code"] if boem else None,
                "horizontal_accuracy_m": self.coordinates.operation["accuracy_m"] if boem else None,
                "horizontal_grid": self.coordinates.operation["grid"] if boem else None,
                "resolution": "40 US survey ft nominal grid spacing" if boem else "15 arc seconds",
                "resolution_m": raster.cell_size_m if raster else None,
                "published_date": raster.published_date if raster else None,
                "license": raster.license if raster else None,
                "provenance": dict(file.provenance or {}),
            })
        if self._blue_stamp():
            release, warning = self._blue_status()
            tiles = release["tiles"] if release else []
            bounds = np.array([tile["bounds"] for tile in tiles])
            sources.append({
                "id": "bluetopo", "code": 4, "interpolated_code": 5,
                "available": bool(tiles), "warning": warning,
                "bounds": bounds[:, :2].min(axis=0).tolist() + bounds[:, 2:].max(axis=0).tolist() if tiles else None,
                "attribution": "NOAA Office of Coast Survey BlueTopo", "source_url": bluetopo.URL,
                "vertical_datum": "NAVD88", "vertical_datum_basis": "published",
                "vertical_datum_source": bluetopo.URL, "vertical_unit": "m", "vertical_positive": "up",
                "horizontal_crs": "UTM per tile", "resolution": "Native grid per tile",
                "provenance": {key: release[key] for key in ("version", "catalog", "bounds", "coverage")
                               if key in release} if release else {},
            })
        return sources

    def _sample_arrays(
        self, longitude: np.ndarray, latitude: np.ndarray, source: str, *,
        slope: bool = False, details: list | None = None,
    ) -> tuple[np.ndarray, ...]:
        if source not in _SELECTIONS:
            raise ValueError(f"Unknown bathymetry source {source!r}")
        if longitude.shape != latitude.shape:
            raise ValueError("Longitude and latitude must have the same shape")
        shape = longitude.shape
        lon, lat = longitude.ravel(), latitude.ravel()
        stamp = self._blue_stamp() if source.startswith("bluetopo") else None
        if stamp and (release := bluetopo.published_release(self.blue_dir, stamp)):
            with self._read_slots:
                values, codes, failed = bluetopo.read_tiles(
                    self.blue_dir, release["tiles"], lon, lat, details=details, slope=slope,
                )
            if failed:
                with self._warning_lock:
                    self._read_errors["bluetopo"] = self.blue_dir, stamp
        else:
            values = np.full(lon.size, np.nan, dtype=np.float32)
            codes = np.zeros(lon.size, dtype=np.uint8)
        rows = np.full(lon.size, -1, dtype=np.int64)
        cols = np.full(lon.size, -1, dtype=np.int64)
        slopes = np.full(lon.size, np.nan)
        spans = np.full(lon.size, np.nan)
        valid = (abs(lon) <= 180) & (abs(lat) <= 90)
        files = self._files(include_boem=source != "gebco")
        for source_id in _SELECTIONS[source]:
            # BOEM can replace interpolation, but never a measured BlueTopo cell.
            needed = codes == 0
            if source_id in BOEM_INPUTS:
                needed |= codes == 5
            pending = np.flatnonzero(valid & needed)
            if not pending.size:
                break
            file = files.get(source_id, _SourceFile())
            layer = self._layer(source_id, file)
            if layer is None:
                continue
            candidates = pending
            x, y = layer.native(lon[candidates], lat[candidates])
            if not np.any(np.isfinite(x) & np.isfinite(y)):
                continue
            try:
                with self._read_slots, rasterio.open(layer.path, sharing=False) as raster:
                    row, col = pixel_indices(raster, x, y)
                    sampled = read_cells(raster, row, col)
                    found = np.isfinite(sampled)
                    if slope and found.any():
                        cell_slopes, cell_spans = _slope(layer, raster, row[found], col[found])
            except OSError:
                with self._warning_lock:
                    self._read_errors[source_id] = file.path, file.stamp
                continue
            indices = candidates[found]
            values[indices] = sampled[found]
            codes[indices] = _SOURCES[source_id][0]
            rows[indices] = row[found]
            cols[indices] = col[found]
            if slope and indices.size:
                slopes[indices], spans[indices] = cell_slopes, cell_spans
        return tuple(array.reshape(shape) for array in (values, codes, rows, cols, slopes, spans))

    def grid(
        self, longitudes: np.ndarray, latitudes: np.ndarray, source: str = "auto",
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return WGS84 elevations and codes, from containing native cells."""
        values, codes, *_ = self._sample_arrays(
            np.asarray(longitudes), np.asarray(latitudes), source,
        )
        return values, codes

    def sample(
        self, points: list[tuple[float, float]], source: str = "auto", *, slope: bool = True,
    ) -> list[dict]:
        """Read the containing native pixel for each longitude and latitude pair."""
        coordinates = np.asarray(points, dtype=np.float64).reshape(-1, 2)
        unique, inverse = np.unique(coordinates, axis=0, return_inverse=True)
        details = [None] * len(unique) if source.startswith("bluetopo") else None
        elevations, codes, rows, cols, slopes, spans = self._sample_arrays(
            unique[:, 0], unique[:, 1], source, slope=slope, details=details,
        )
        source_ids = (None, *_SOURCES, *_BLUE_SOURCES)
        result = []
        for (lon, lat), idx in zip(coordinates, inverse):
            elevation = float(elevations[idx]) if codes[idx] else None
            sample = {
                "longitude": float(lon) if np.isfinite(lon) else None,
                "latitude": float(lat) if np.isfinite(lat) else None,
                "elevation_m": elevation,
                "depth_m": -elevation if elevation is not None and elevation <= 0 else None,
                "slope_deg": float(slopes[idx]) if np.isfinite(slopes[idx]) else None,
                "slope_span_m": float(spans[idx]) if np.isfinite(spans[idx]) else None,
                "source": source_ids[codes[idx]],
                "row": int(rows[idx]) if codes[idx] else None,
                "col": int(cols[idx]) if codes[idx] else None,
            }
            if details is not None:
                sample["bluetopo_coverage"] = details[idx]["coverage"] if details[idx] else "missing"
                if codes[idx] >= 4:
                    sample.update(details[idx])
            result.append(sample)
        return result


@lru_cache(maxsize=4)
def horizontal_coordinates(horizontal_grid: Path) -> GulfCoordinates:
    return GulfCoordinates(horizontal_grid)


def terrain_for_data(
    data_dir: Path, gebco: Path | None = None, boem_dir: Path | None = None,
    horizontal_grid: Path | None = None, vdatum_grid: Path | None = None,
    bluetopo_dir: Path | None = None,
) -> Bathymetry:
    raw = data_dir / "unzipped"
    boem = (boem_dir or data_dir / "bathymetry" / "boem").expanduser().resolve()
    return Bathymetry(
        (gebco or raw / "GEBCO_2025_Gulf.cog.tif").expanduser().resolve(), boem,
        (bluetopo_dir or boem.parent / "bluetopo").expanduser().resolve(),
        horizontal_coordinates((horizontal_grid or raw / _GRID_NAME).expanduser().resolve()),
        (vdatum_grid or raw / _VDATUM_NAME).expanduser().resolve(),
    )
