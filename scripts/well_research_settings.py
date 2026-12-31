"""Per-machine data-directory settings for the CX O&G research CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path


DATA_DIR_ENV = "CX_OG_DATA_DIR"


def config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "cx-og-well-research" / "config.json"


def saved_data_dir() -> Path | None:
    paths = [config_path()]
    if os.name == "nt":
        # Codex can redirect LOCALAPPDATA while leaving the user profile readable.
        paths.append(Path.home() / "AppData" / "Local" / "cx-og-well-research" / "config.json")
    for path in dict.fromkeys(paths):
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
            value = config.get("data_dir") if isinstance(config, dict) else None
            if isinstance(value, str) and value.strip():
                directory = Path(value).expanduser()
                if directory.is_dir():
                    return directory
        except (OSError, ValueError, RuntimeError):
            continue
    return None


def project_data_dir() -> Path | None:
    working_dir = Path.cwd()
    roots = (working_dir, *working_dir.parents)
    for root in roots:
        config = _project_config(root)
        if config is None:
            raise ValueError(f"Cannot read CX project configuration in {root}; check its YAML files and PyYAML.")
        if "PARQUET_FOLDER_PATH" not in config:
            continue
        value = config["PARQUET_FOLDER_PATH"]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"PARQUET_FOLDER_PATH in {root} must name the CX data folder.")
        directory = root / Path(value).expanduser()
        if not (directory / "df_boreholes.parquet").is_file():
            raise FileNotFoundError(
                f"CX project data is unavailable at {directory}; check PARQUET_FOLDER_PATH "
                f"in {root}. Automatic discovery requires df_boreholes.parquet."
            )
        return directory
    for root in roots:
        directory = root / "data"
        if (directory / "df_boreholes.parquet").is_file():
            return directory
    return None


def resolve_data_dir(explicit: Path | None = None) -> Path:
    configured = explicit
    source = "--data-dir"
    if configured is None and os.environ.get(DATA_DIR_ENV):
        configured = Path(os.environ[DATA_DIR_ENV])
        source = DATA_DIR_ENV
    if configured is None:
        configured = saved_data_dir()
        source = str(config_path())
    if configured is None:
        configured = project_data_dir()
        source = "the current project's Parquet path"
    if configured is None:
        raise FileNotFoundError(
            "No available CX O&G data folder was found in saved settings or the "
            "current project and its parents (PARQUET_FOLDER_PATH or data/df_boreholes.parquet). "
            "Run from the CX project, pass --data-dir, or configure the data folder."
        )

    resolved = configured.expanduser().resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(
            f"The CX O&G data folder configured by {source} is unavailable: {resolved}. "
            f"Correct or remove the {source} path before retrying."
        )
    return resolved


def save_data_dir(data_dir: Path) -> Path:
    destination = config_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps({"data_dir": str(data_dir.resolve())}, indent=2) + "\n",
        encoding="utf-8",
    )
    return destination


def _project_config(root: Path) -> dict | None:
    shared = root / "config.yaml"
    if not shared.is_file():
        return {}
    try:
        import yaml
    except ImportError:
        return None
    try:
        config = {}
        for path in (shared, root / "config.local.yaml"):
            if path.is_file():
                values = yaml.safe_load(path.read_text(encoding="utf-8"))
                if isinstance(values, dict):
                    config.update(values)
                elif values is not None:
                    return None
        return config
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return None


def publication_paths(data_dir: Path, keys) -> dict[str, Path]:
    """Use optional local publication paths only when the CX configuration names this dataset."""
    root = data_dir.parent
    config = _project_config(root) or {}
    value = config.get("PARQUET_FOLDER_PATH")
    try:
        if not isinstance(value, str) or not value or (root / value).resolve() != data_dir:
            return {}
        return {key: root / config[key] for key in keys if isinstance(config.get(key), str) and config[key]}
    except (OSError, ValueError, RuntimeError):
        return {}
