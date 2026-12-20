"""XDG paths for forest.  None of these ever hold note content."""

from __future__ import annotations

import os
from pathlib import Path

APP = "forest"


def _xdg(var: str, default: str) -> Path:
    value = os.environ.get(var, "")
    p = Path(value) if value and os.path.isabs(value) else Path.home() / default
    return p / APP


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config")


def data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share")


def state_dir() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state")


def models_dir() -> Path:
    return data_dir() / "models"
