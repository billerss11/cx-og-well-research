from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd
import pytest


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"
_app_repo = os.environ.get("CX_OG_APP_REPO")
_data_dir = os.environ.get("CX_OG_DATA_DIR")
APP_REPO = Path(_app_repo).expanduser() if _app_repo else None
DATA_DIR = (
    Path(_data_dir).expanduser()
    if _data_dir
    else APP_REPO / "data"
    if APP_REPO
    else None
)
CLI = SCRIPTS / "cx_og_research.py"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def write_fixture(data_dir: Path, filename: str, rows: list[dict]) -> None:
    pd.DataFrame(rows).to_parquet(data_dir / filename, index=False)


@pytest.fixture
def write_parquet():
    return write_fixture


def require_desktop():
    """Only opt-in parity tests may import a separate desktop checkout."""
    if APP_REPO is None:
        pytest.skip("Set CX_OG_APP_REPO to run live backend comparisons.", allow_module_level=True)
    if not (APP_REPO / "backend").is_dir() or not DATA_DIR.is_dir():
        raise pytest.UsageError("Check the configured CX desktop checkout and data directory")
    if str(APP_REPO) not in sys.path:
        sys.path.append(str(APP_REPO))


@pytest.fixture(scope="session")
def desktop():
    require_desktop()
    from backend.app import create_app
    from backend.config import Settings
    from fastapi.testclient import TestClient

    settings = Settings.from_project(APP_REPO)
    assert settings.data_directory.resolve() == DATA_DIR.resolve(), "Compare the same release on both sides."
    client = TestClient(create_app(settings))
    try:
        yield client
    finally:
        client.close()
