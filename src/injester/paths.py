"""Per-OS folders for config, cache and state."""

from __future__ import annotations

from pathlib import Path

from platformdirs import PlatformDirs

from injester._meta import APP_NAME

_dirs = PlatformDirs(appname=APP_NAME, appauthor=False)


def config_dir() -> Path:
    """config.toml, sources.toml and the optional config-folder .env."""
    return Path(_dirs.user_config_dir)


def cache_dir() -> Path:
    """Synced catalog, search vectors, HTTP cache."""
    return Path(_dirs.user_cache_dir)


def state_dir() -> Path:
    """state.json (last update check), REPL history."""
    return Path(_dirs.user_state_dir)


def data_dir() -> Path:
    """Add-ons that keep their own environment (the OpenBB add-on)."""
    return Path(_dirs.user_data_dir)


def ensure_dirs() -> None:
    for d in (config_dir(), cache_dir(), state_dir()):
        d.mkdir(parents=True, exist_ok=True)
