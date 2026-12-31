from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from well_research_settings import config_path, resolve_data_dir


@pytest.fixture(autouse=True)
def isolated_paths(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "sandbox"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "sandbox"))
    monkeypatch.delenv("CX_OG_DATA_DIR", raising=False)
    monkeypatch.chdir(home)


def save_setting(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="Windows per-user settings")
@pytest.mark.parametrize("sandbox_value", [None, [], {"data_dir": 42}, {"data_dir": "gone"}])
def test_redirected_localappdata_finds_original_config(tmp_path, sandbox_value):
    data = tmp_path / "original-data"
    data.mkdir()
    original = Path.home() / "AppData" / "Local" / "cx-og-well-research" / "config.json"
    save_setting(original, {"data_dir": str(data)})
    if sandbox_value is not None:
        save_setting(config_path(), sandbox_value)

    assert resolve_data_dir() == data.resolve()
    if sandbox_value is None:
        assert not config_path().is_file()
    assert json.loads(original.read_text(encoding="utf-8")) == {"data_dir": str(data)}


def test_nested_project_uses_relative_config_and_local_override(tmp_path, monkeypatch):
    project = tmp_path / "project"
    data = project / "local-parquet"
    data.mkdir(parents=True)
    (data / "df_boreholes.parquet").touch()
    (project / "config.yaml").write_text("PARQUET_FOLDER_PATH: missing\n", encoding="utf-8")
    (project / "config.local.yaml").write_text(
        'PARQUET_FOLDER_PATH: "local-parquet" # project-relative\n', encoding="utf-8"
    )
    nested = project / "scripts" / "research"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    save_setting(config_path(), {"data_dir": str(tmp_path / "old-checkout")})

    assert resolve_data_dir() == data.resolve()


@pytest.mark.parametrize("saved_value", [[], {"data_dir": False}, {"data_dir": "gone"}])
def test_project_data_fallback_skips_invalid_saved_settings(tmp_path, monkeypatch, saved_value):
    data = tmp_path / "project" / "data"
    data.mkdir(parents=True)
    (data / "df_boreholes.parquet").touch()
    save_setting(config_path(), saved_value)
    monkeypatch.chdir(data.parent)

    assert resolve_data_dir() == data.resolve()


def test_project_fallback_ignores_unrelated_parquet(tmp_path, monkeypatch):
    data = tmp_path / "project" / "data"
    data.mkdir(parents=True)
    (data / "unrelated.parquet").touch()
    monkeypatch.chdir(data.parent)

    with pytest.raises(FileNotFoundError):
        resolve_data_dir()


def test_override_and_saved_setting_priority(tmp_path, monkeypatch):
    explicit, environment, saved, project = [tmp_path / name for name in ("explicit", "env", "saved", "project")]
    for folder in (explicit, environment, saved, project / "data"):
        folder.mkdir(parents=True)
    (project / "data" / "df_boreholes.parquet").touch()
    monkeypatch.chdir(project)
    save_setting(config_path(), {"data_dir": str(saved)})
    monkeypatch.setenv("CX_OG_DATA_DIR", str(environment))

    assert resolve_data_dir(explicit) == explicit.resolve()
    assert resolve_data_dir() == environment.resolve()
    monkeypatch.delenv("CX_OG_DATA_DIR")
    assert resolve_data_dir() == saved.resolve()


def test_project_configuration_wins_over_nested_data_fixture(tmp_path, monkeypatch):
    project = tmp_path / "project"
    data = project / "current-parquet"
    fixture = project / "scripts" / "data"
    for folder in (data, fixture):
        folder.mkdir(parents=True)
        (folder / "df_boreholes.parquet").touch()
    (project / "config.yaml").write_text("PARQUET_FOLDER_PATH: current-parquet\n", encoding="utf-8")
    monkeypatch.chdir(fixture.parent)

    assert resolve_data_dir() == data.resolve()


@pytest.mark.parametrize(
    "configuration,local_configuration",
    [
        ("PARQUET_FOLDER_PATH: current-parquet\n", "PARQUET_FOLDER_PATH: [\n"),
        ("- invalid-root\n", None),
        ("PARQUET_FOLDER_PATH: missing\n", None),
        ("PARQUET_FOLDER_PATH: 42\n", None),
    ],
)
def test_broken_project_does_not_select_old_data(tmp_path, monkeypatch, configuration, local_configuration):
    project = tmp_path / "project"
    for folder in (project / "data", tmp_path / "data"):
        folder.mkdir(parents=True)
        (folder / "df_boreholes.parquet").touch()
    (project / "config.yaml").write_text(configuration, encoding="utf-8")
    if local_configuration is not None:
        (project / "config.local.yaml").write_text(local_configuration, encoding="utf-8")
    monkeypatch.chdir(project)

    with pytest.raises((ValueError, FileNotFoundError)):
        resolve_data_dir()


@pytest.mark.parametrize("source", ["explicit", "environment"])
def test_invalid_override_does_not_silently_change_dataset(tmp_path, monkeypatch, source):
    data = tmp_path / "data"
    data.mkdir()
    save_setting(config_path(), {"data_dir": str(data)})
    missing = tmp_path / "missing"
    if source == "environment":
        monkeypatch.setenv("CX_OG_DATA_DIR", str(missing))
    with pytest.raises(FileNotFoundError, match="unavailable"):
        resolve_data_dir(missing if source == "explicit" else None)
