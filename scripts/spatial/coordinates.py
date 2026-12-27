"""Horizontal display coordinates for the BOEM/BSEE well and survey datasets."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import numpy as np
import pandas as pd
from pyproj import Transformer
from pyproj.enums import TransformDirection
from pyproj.exceptions import ProjError



_LOGGER = logging.getLogger(__name__)
_GULF_BOUNDS = (-97.22, 23.82, -81.17, 30.25)  # west, south, east, north
_GULF_GIS_BOUNDS = (-97.4, 23.75, -81.1, 30.4)
_GRID_NAME = "us_noaa_conus.tif"
_GRID_SHA256 = "44611d823c48e5347500ee6afe40ff33d2b88cf817bf59f705ed4a4c3bd687d7"

def _select_gulf_transform(grid_path: Path) -> tuple[Transformer, dict]:
    metadata = {
        "source_crs": "EPSG:4267",
        "target_crs": "EPSG:4326",
        "bounds": list(_GULF_BOUNDS),
        "scope": (
            "US Gulf of Mexico OCS. Use the bounding box to screen points from known Gulf "
            "sources. The accuracy describes the transformation and excludes source position error."
        ),
        "preferred_grid": _GRID_NAME,
        "preferred_grid_sha256": _GRID_SHA256,
        "preferred_grid_url": f"https://cdn.proj.org/{_GRID_NAME}",
    }
    try:
        grid_digest = hashlib.sha256(grid_path.read_bytes()).hexdigest()
    except FileNotFoundError:
        reason = "The local NOAA NADCON grid is missing."
    except OSError:
        reason = "The local NOAA NADCON grid could not be read."
    else:
        reason = "The local NOAA NADCON grid failed SHA-256 verification."
        if grid_digest == _GRID_SHA256:
            # EPSG:15851 with its pinned local grid and longitude-first axes.
            try:
                transform = Transformer.from_pipeline(
                    f'+proj=hgridshift +grids="{grid_path.resolve().as_posix()}"'
                )
            except ProjError:
                reason = "PROJ could not open the verified local NOAA NADCON grid."
            else:
                return transform, {
                    **metadata,
                    "code": "EPSG:15851",
                    "name": "NAD27 to WGS 84 (79)",
                    "method": "NOAA NADCON, with NAD83 approximating WGS 84",
                    "accuracy_m": 5.0,
                    "grid": _GRID_NAME,
                    "grid_policy": "Use the verified local grid for the lifetime of the process.",
                    "gis_bounds": list(_GULF_GIS_BOUNDS),
                    "gis_published_bounds": [-129.17, 23.81, -65.69, 49.38],
                    "gis_scope": (
                        "Known BOEM Gulf GIS layers may extend beyond the EPSG area of use. "
                        "The grid covers this display envelope, with unknown accuracy outside that area."
                    ),
                    "reference": "https://epsg.io/15851",
                }

    # EPSG:15856, Clarke 1866 to WGS 84 via the EnSoCo geocentric translations.
    transform = Transformer.from_pipeline(
        "+proj=pipeline +step +proj=unitconvert +xy_in=deg +xy_out=rad "
        "+step +proj=cart +ellps=clrk66 "
        "+step +proj=helmert +x=-7 +y=158 +z=172 "
        "+step +inv +proj=cart +ellps=WGS84 "
        "+step +proj=unitconvert +xy_in=rad +xy_out=deg"
    )
    return transform, {
        **metadata,
        "code": "EPSG:15856",
        "name": "NAD27 to WGS 84 (84)",
        "method": "EnSoCo geocentric translation for the US Gulf of Mexico OCS",
        "accuracy_m": 8.0,
        "grid": None,
        "grid_policy": f"{reason} Use the offline EPSG:15856 fallback for the lifetime of the process.",
        "gis_bounds": list(_GULF_BOUNDS),
        "gis_published_bounds": list(_GULF_BOUNDS),
        "reference": "https://epsg.io/15856",
    }


def _coordinate_array(value) -> np.ndarray:
    array = np.asarray(value)
    try:
        return array.astype(np.float64, copy=False)
    except (TypeError, ValueError):
        parsed = pd.to_numeric(array.reshape(-1), errors="coerce")
        return parsed.reshape(array.shape).astype(np.float64, copy=False)


def _coordinate_pair(longitude, latitude) -> tuple[np.ndarray, np.ndarray]:
    lon, lat = _coordinate_array(longitude), _coordinate_array(latitude)
    if lon.shape != lat.shape:
        raise ValueError("Longitude and latitude must have the same shape")
    return lon, lat


class GulfCoordinates:
    def __init__(self, grid_path: Path):
        self.transformer, self.operation = _select_gulf_transform(grid_path)
        self.version = 'bsee-horizontal-v1-' + self.operation['code'].lower().replace(':', '')

    def _convert(
        self, lon: np.ndarray, lat: np.ndarray, gulf, identity, bounds=_GULF_BOUNDS,
        direction=TransformDirection.FORWARD,
    ):
        valid = (np.abs(lon) <= 180) & (np.abs(lat) <= 90)
        out_lon = np.where(valid & identity, lon, np.nan)
        out_lat = np.where(valid & identity, lat, np.nan)
        west, south, east, north = bounds
        gulf = gulf & (west <= lon) & (lon <= east) & (south <= lat) & (lat <= north)
        if np.any(gulf):
            x, y = lon[gulf], lat[gulf]
            if x.size == 1:
                converted_lon, converted_lat = self.transformer.transform(
                    float(x[0]), float(y[0]), direction=direction,
                )
            else:
                converted_lon, converted_lat = self.transformer.transform(x, y, direction=direction)
            converted_valid = np.isfinite(converted_lon) & np.isfinite(converted_lat)
            if not np.all(converted_valid):
                _LOGGER.warning(
                    "%s failed for %d Gulf coordinate pairs",
                    self.operation["code"],
                    np.count_nonzero(~converted_valid),
                )
            out_lon[gulf] = np.where(converted_valid, converted_lon, np.nan)
            out_lat[gulf] = np.where(converted_valid, converted_lat, np.nan)
        if lon.ndim == 0:
            return out_lon.item(), out_lat.item()
        return out_lon, out_lat


    def gulf_gis_to_wgs84(self, longitude, latitude):
        """Convert known NAD27 BOEM Gulf GIS vertices for map display.

        The verified grid covers the wider BOEM GIS envelope. Treat positions
        beyond the operation's EPSG area of use as display coordinates with unknown
        accuracy. With the EnSoCo fallback, coordinates outside its area return NaN.
        """
        lon, lat = _coordinate_pair(longitude, latitude)
        return self._convert(lon, lat, gulf=True, identity=False, bounds=self.operation["gis_bounds"])


    def wgs84_to_gulf_gis(self, longitude, latitude):
        """Invert the project's selected datum operation for BOEM NAD27 sampling."""
        lon, lat = _coordinate_pair(longitude, latitude)
        west, south, east, north = self.operation["gis_bounds"]
        # Allow the datum shift across the screening boundary, then enforce it in NAD27.
        x, y = self._convert(
            lon, lat, gulf=True, identity=False,
            bounds=(west - .001, south - .001, east + .001, north + .001),
            direction=TransformDirection.INVERSE,
        )
        inside = (west - 1e-9 <= x) & (x <= east + 1e-9) & (south - 1e-9 <= y) & (y <= north + 1e-9)
        if lon.ndim == 0:
            return (x, y) if inside else (np.nan, np.nan)
        return np.where(inside, x, np.nan), np.where(inside, y, np.nan)
