"""Read one verified publication. Only the configured data directory is required."""

from __future__ import annotations

import hashlib
import json
from functools import cached_property
from pathlib import Path

import duckdb

from well_research_current import ResearchDataError, publication_metadata


class Sources:
    def __init__(self, data_dir: Path):
        self.data_directory = data_dir.resolve()

    def _dataset(self, filename: str) -> str:
        path = (self.data_directory / filename).resolve()
        if path.parent != self.data_directory or not path.is_file():
            raise ResearchDataError(f"Configured dataset is unavailable: {filename}")
        return path.as_posix().replace("'", "''")

    @staticmethod
    def _rows(sql, params=None):
        with duckdb.connect() as db:
            cursor = db.execute(sql, params or [])
            names = [c[0] for c in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]

    @cached_property
    def _pipeline(self):
        try:
            raw = (self.data_directory / "pipeline_manifest.json").read_bytes()
            return publication_metadata(raw), hashlib.sha256(raw).hexdigest()
        except (OSError, TypeError, ValueError) as error:
            raise ResearchDataError(f"CX publication unavailable: {error}") from error

    @property
    def publication(self):
        return self._pipeline[0]

    @cached_property
    def _release(self):
        try:
            root = (self.data_directory / "app_ready").resolve()
            pointer = json.loads((root / "current.json").read_bytes())
            version = (root / pointer["version_dir"]).resolve()
            if not version.is_relative_to(root) or pointer["schema_version"] != 1:
                raise ValueError("invalid release pointer")
            raw = (version / "manifest.json").read_bytes()
            if hashlib.sha256(raw).hexdigest() != pointer["manifest_sha256"]:
                raise ValueError("release manifest differs from the current pointer")
            manifest = json.loads(raw)
            if manifest["schema_version"] != 1 or (
                manifest["source_pipeline_manifest"]["sha256"] != self._pipeline[1]
            ):
                raise ValueError("report and CX data releases do not match")
            if not isinstance(manifest["outputs"], list):
                raise ValueError("invalid release inventory")
            return version, manifest
        except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
            raise ResearchDataError(f"Published reports unavailable: {error}") from error

    @property
    def version_dir(self):
        return self._release[0]

    @property
    def manifest(self):
        return self._release[1]

    def artifact(self, name: str, versions=None) -> Path:
        """Check the artifact's location, supported definition, size and digest."""
        try:
            entries = [row for row in self.manifest["outputs"] if row["file"] == name]
            if len(entries) != 1:
                raise ValueError("report is absent or duplicated")
            entry = entries[0]
            version = entry.get("definition_version", 1)
            if versions is not None and version not in versions:
                raise ValueError(f"unsupported report definition v{version}")
            path = (self.version_dir / name).resolve()
            if not path.is_relative_to(self.version_dir) or path.stat().st_size != entry["bytes"]:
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
