"""API keys: read from the environment, then ./.env, then the config-folder .env.

Values are only ever returned to the code that sends them to their API: never
printed, logged, or written to sources.toml.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote, quote_plus

from dotenv import dotenv_values

from injester import paths


def env_files(cwd: Path | None = None) -> list[Path]:
    return [(cwd or Path.cwd()) / ".env", paths.config_dir() / ".env"]


_handed_out: set[str] = set()  # values get() returned: redact() hides them


def redact(text: str) -> str:
    """Hide any key inJester has read, plain or URL-encoded, in a message."""
    for value in _handed_out:
        for form in {value, quote(value, safe=""), quote_plus(value)}:
            text = text.replace(form, "***")
    return text


def get(name: str, cwd: Path | None = None) -> str | None:
    value = _get(name, cwd)
    if value and len(value) >= 4:
        _handed_out.add(value)
    return value


def _get(name: str, cwd: Path | None = None) -> str | None:
    value = os.environ.get(name)
    if value:
        return value
    for file in env_files(cwd):
        if file.is_file():
            try:
                value = dotenv_values(file).get(name)
            except (OSError, UnicodeDecodeError):
                continue
            if value:
                return value
    return None


def names(cwd: Path | None = None) -> list[str]:
    """Variable names defined in the .env files (names only, never values)."""
    found: list[str] = []
    for file in env_files(cwd):
        if file.is_file():
            try:
                found += [n for n in dotenv_values(file) if n not in found]
            except (OSError, UnicodeDecodeError):
                continue
    return found


class MissingKey(Exception):
    def __init__(self, name: str):
        self.name = name
        where = " or ".join(str(f) for f in env_files())
        super().__init__(f"This source needs {name}. Add a line  {name}=your-key  to {where}")
