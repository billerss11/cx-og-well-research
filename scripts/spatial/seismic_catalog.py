"""Read published NAMSS survey metadata and compute horizontal coverage proximity."""

import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit
from zipfile import is_zipfile

import numpy as np
from pyproj import Transformer
from shapely import Point, STRtree, box, clip_by_rect, covers, distance, segmentize, transform
from shapely.errors import GEOSException
from shapely.geometry import shape

from spatial.seismic_index import local_volumes


PUBLICATION = "seismic/catalog/catalog.json"
SOURCE_HOST = "walrus.wr.usgs.gov"
SOURCE_URL = f"https://{SOURCE_HOST}/namss/search/"
SCHEMA_VERSION = 1
SURVEY_FIELDS = (
    "survey_id", "title", "dimension", "source_url", "contributor", "year", "release_date", "formats",
    "coverage_kind", "coverage_source_url", "coordinate_operation", "download_url", "navigation_url",
    "navigation_size_label", "size_bytes", "size_label", "size_is_estimate", "source_datum", "details_status",
)
_COVERAGE_TYPES = {"footprint": {"Polygon", "MultiPolygon"}, "trackline": {"LineString", "MultiLineString"}}


def _source_path(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != SOURCE_HOST:
        raise ValueError("Unexpected NAMSS source URL.")
    return parts.path


def _local_status(seismic_directory, survey, ready_ids):
    if survey["survey_id"] in ready_ids:
        return "ready"
    if not survey.get("download_url"):
        return "unknown"
    name = Path(_source_path(survey["download_url"])).name
    archive = seismic_directory / "archives" / name
    try:
        if archive.with_name(name + ".aria2").exists():
            return "missing"
        size = archive.stat().st_size
        if survey.get("size_bytes") is not None and not survey.get("size_is_estimate"):
            if size != survey["size_bytes"]:
                return "missing"
        return "downloaded" if is_zipfile(archive) else "missing"
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unknown"


class SeismicCatalog:
    def __init__(self, data_directory):
        self._directory = data_directory / "seismic"
        self.surveys = {}
        self.source_url = SOURCE_URL
        self.refreshed_at = None
        try:
            publication = json.loads((data_directory / PUBLICATION).read_text(encoding="utf-8"))
            self._read(publication)
        except FileNotFoundError:
            self.status = "missing"
        except (OSError, ValueError, KeyError, TypeError, AttributeError, GEOSException):
            self.status = "unavailable"
        else:
            self.status = "available"

    def _read(self, publication):
        if publication["version"] != SCHEMA_VERSION:
            raise ValueError("Unsupported NAMSS catalog version.")
        surveys = {}
        for survey in publication["surveys"]:
            survey_id = survey["survey_id"]
            match = re.fullmatch(r"/namss/survey/([a-z0-9][a-z0-9-]*)/", _source_path(survey["source_url"]))
            if match is None or survey_id != match.group(1) or survey_id in surveys:
                raise ValueError("Invalid NAMSS survey ID.")
            if survey.get("download_url") and not Path(_source_path(survey["download_url"])).name:
                raise ValueError("NAMSS download URL lacks a filename.")
            surveys[survey_id] = {field: survey[field] for field in SURVEY_FIELDS if field in survey}

        geometry_ids, geometries = [], []
        for feature in publication["coverage"]["features"]:
            properties = feature["properties"]
            survey_id = properties["survey_id"]
            kind = properties["coverage_kind"]
            geometry = shape(feature["geometry"])
            if (kind != surveys[survey_id]["coverage_kind"] or geometry.is_empty
                    or geometry.geom_type not in _COVERAGE_TYPES[kind]):
                raise ValueError("Invalid NAMSS coverage geometry.")
            geometry_ids.append(survey_id)
            geometries.append(geometry)
        if surveys.keys() != set(geometry_ids):
            raise ValueError("NAMSS survey and coverage IDs disagree.")

        self._tree = STRtree(geometries)
        self._geometry_ids = geometry_ids
        self.source_url, self.refreshed_at = publication["source_url"], publication["refreshed_at"]
        self.surveys = surveys

    def metadata(self):
        return {"status": self.status, "source_url": self.source_url, "refreshed_at": self.refreshed_at,
                "crs": "EPSG:4326", "catalog_survey_count": len(self.surveys) if self.status == "available" else None}

    def listing(self, matches=None):
        if self.status != "available":
            return []
        surveys = self.surveys if matches is None else {key: self.surveys[key] for key in matches}
        ready_ids = {volume["survey_id"] for volume in local_volumes(self._directory)}
        rows = []
        for survey_id, survey in surveys.items():
            relationship, distance_km = matches[survey_id] if matches is not None else (None, None)
            rows.append({**survey, "local_status": _local_status(self._directory, survey, ready_ids),
                         "relationship": relationship, "distance_km": distance_km})
        return rows

    def nearby(self, longitude, latitude, radius_km):
        if self.status != "available":
            return {}
        # Screen with a conservative degree envelope. Final distances use a WGS84 azimuthal equidistant projection.
        delta_latitude = radius_km / 110
        far_latitude = min(89.99, abs(latitude) + delta_latitude)
        delta_longitude = min(180, delta_latitude / math.cos(math.radians(far_latitude)))
        bounds = (longitude - delta_longitude, latitude - delta_latitude,
                  longitude + delta_longitude, latitude + delta_latitude)
        candidates = np.sort(self._tree.query(box(*bounds)))
        if not len(candidates):
            return {}

        geometries = self._tree.geometries[candidates]
        inside = covers(geometries, Point(longitude, latitude))
        distances = np.zeros(len(candidates))
        if not inside.all():
            project = Transformer.from_pipeline(
                f"+proj=aeqd +lat_0={latitude} +lon_0={longitude} +ellps=WGS84 +units=m"
            ).transform
            # Densify source edges before projection to preserve their path.
            clipped = clip_by_rect(geometries[~inside], *bounds)
            dense = segmentize(clipped, max_segment_length=0.05)
            distances[~inside] = distance(transform(dense, project, interleaved=False), Point(0, 0)) / 1000

        matches = {}
        for index, point_inside, distance_km in zip(candidates, inside, distances, strict=True):
            if not math.isfinite(distance_km) or distance_km > radius_km:
                continue
            survey_id = self._geometry_ids[index]
            footprint = self.surveys[survey_id]["coverage_kind"] == "footprint"
            if footprint and point_inside:
                relationship = "inside_footprint"
            else:
                relationship = "near_footprint" if footprint else "near_trackline"
            previous = matches.get(survey_id)
            if previous is None or distance_km < previous[1] or relationship == "inside_footprint":
                matches[survey_id] = (relationship, float(distance_km))
        return dict(sorted(matches.items(), key=lambda item: (item[1][0] != "inside_footprint", item[1][1], item[0])))
