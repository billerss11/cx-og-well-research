"""Read the desktop application's existing version 1 SEG-Y publications."""

from __future__ import annotations

import json
import re
import stat
from urllib.parse import urlsplit

import numpy as np


ID_PATTERN = r"[a-z0-9][a-z0-9_-]{0,95}"
TRACE_DTYPE = np.dtype([("inline", "<i4"), ("crossline", "<i4"), ("xy", "<f8", (2,)), ("live", "?")])
KINDS = {"2d": {"line", "trace"}, "3d": {"inline", "crossline", "trace", "transect"}}


def _web_url(value):
    if not isinstance(value, str):
        return False
    uri = urlsplit(value)
    return uri.scheme in {"http", "https"} and uri.hostname and not (uri.username or uri.password)


def read_volume(seismic_directory, identifier):
    if not re.fullmatch(ID_PATTERN, identifier):
        return None
    try:
        root = (seismic_directory / "volumes").resolve()
        folder = root / identifier
        manifest = folder / "manifest.json"
        if folder.is_symlink() or folder.resolve().parent != root or manifest.is_symlink():
            return None
        stamp = manifest.stat()
        if not stat.S_ISREG(stamp.st_mode) or stamp.st_size > 2_000_000:
            return None
        volume = json.loads(manifest.read_text(encoding="utf-8"))
        if (volume["version"] != 1 or volume["id"] != identifier or volume["kind"] not in KINDS
                or not re.fullmatch(ID_PATTERN, volume["survey_id"]) or not isinstance(volume["label"], str)
                or any(type(volume[key]) is not int or volume[key] <= 0 for key in ("trace_count", "sample_count"))
                or not isinstance(volume["modes"], list) or not volume["modes"]
                or not set(volume["modes"]) <= KINDS[volume["kind"]]
                or not isinstance(volume["map_available"], bool) or volume["endian"] not in {"big", "little"}
                or not _web_url(volume["source_url"])):
            return None
        geometry = volume["map_geometry"]
        if geometry is not None and (
            geometry["type"] not in {"Point", "LineString", "MultiLineString", "Polygon"}
            or not isinstance(geometry["coordinates"], list)
        ):
            return None
        for key in ("inlines", "crosslines"):
            labels = volume[key]
            if not isinstance(labels, list) or any(type(label) is not int for label in labels):
                return None
            if volume["kind"] == "3d" and (not labels or any(a >= b for a, b in zip(labels, labels[1:]))):
                return None
        vertical = volume["vertical"]
        if (vertical["domain"] not in {"time", "depth", "unknown"}
                or vertical["unit"] not in {"ms", "m", "ft", None}
                or vertical.get("datum") is not None and not isinstance(vertical["datum"], str)
                or vertical.get("time_reference") not in {"one_way", "two_way", None}
                or not np.isfinite([volume["sample_start"], volume["sample_step"]]).all()
                or volume["sample_step"] <= 0):
            return None
        if "transect" in volume["modes"] and (
            not isinstance(volume["source_crs"], str) or np.shape(volume["affine"]) != (3, 2)
            or not np.isfinite(volume["affine"]).all()
        ):
            return None
        if volume.get("navigation_url") is not None and not _web_url(volume["navigation_url"]):
            return None
        spacing = volume.get("trace_spacing_m")
        live = volume.get("live_trace_count")
        if (spacing is not None and (not np.isfinite(spacing) or spacing <= 0)
                or live is not None and (type(live) is not int or not 0 <= live <= volume["trace_count"])
                or any(volume.get(key) is not None and not isinstance(volume[key], str)
                       for key in ("source_member", "navigation_line"))):
            return None
        required = ["data.sgy", "traces.npy"]
        if volume["kind"] == "3d":
            required.append("grid.npy")
        for name in required:
            path = folder / name
            stamp = path.stat()
            if (path.is_symlink() or not stat.S_ISREG(stamp.st_mode)
                    or volume["files"][name] != [stamp.st_size, stamp.st_mtime_ns]):
                return None
        return volume
    except (OSError, ValueError, TypeError, KeyError):
        return None


def local_volumes(seismic_directory):
    try:
        folders = sorted((seismic_directory / "volumes").iterdir())
    except OSError:
        return []
    return [volume for folder in folders if (volume := read_volume(seismic_directory, folder.name)) is not None]
