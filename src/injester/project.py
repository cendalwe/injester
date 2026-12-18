"""Project settings: an injester.toml found in the current folder or any parent (like .git).

    target = "/media/ollie/datasets/injester-data"   # where outputs are saved

A relative target is resolved against the folder that holds injester.toml.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from injester import paths

PROJECT_FILE = "injester.toml"

TEMPLATE = """\
# inJester project settings. inJester finds this file in this folder or any
# subfolder you start it from, the same way git finds .git.

# Where downloaded files are saved. Absolute, or relative to this file's folder.
# Each source gets its own subfolder inside it, e.g. <target>/PA0001-worldbank/.
target = {target}
"""


@dataclass(frozen=True)
class Project:
    file: Path
    target: Path | None
    problem: str | None = None  # a readable message when the file has a mistake

    @property
    def root(self) -> Path:
        return self.file.parent


def _read_toml(path: Path) -> dict[str, Any]:
    with path.open("rb") as f:
        return tomllib.load(f)


_UNQUOTED_TARGET = re.compile(r"^\s*target\s*=\s*([^\"'#\[{\s][^#]*?)\s*(#.*)?$", re.M)


def _resolve(folder: Path, raw: str) -> Path:
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (folder / p)


def read(file: Path) -> Project:
    """Read one injester.toml. Never raises: mistakes come back in Project.problem."""
    folder = file.parent
    try:
        data = _read_toml(file)
    except OSError as exc:
        return Project(file, None, f"{file} can't be read: {exc.strerror or exc}")
    except tomllib.TOMLDecodeError as exc:
        # The most common hand-edit mistake: a path without quotes. Recover it.
        match = _UNQUOTED_TARGET.search(file.read_text(encoding="utf-8", errors="replace"))
        if match:
            raw = match.group(1)
            return Project(
                file,
                _resolve(folder, raw),
                f'{file}: put the path in quotes, like  target = "{raw}"',
            )
        return Project(file, None, f"{file} has a mistake: {exc}")
    raw = data.get("target")
    if raw is None:
        return Project(file, None)
    if not isinstance(raw, str) or not raw.strip():
        return Project(file, None, f"{file}: target must be a folder path in quotes")
    return Project(file, _resolve(folder, raw))


def find(start: Path) -> Project | None:
    start = start.resolve()
    for folder in (start, *start.parents):
        file = folder / PROJECT_FILE
        if file.is_file():
            return read(file)
    return None


def init(folder: Path, target: str) -> Path:
    """Write injester.toml in folder. Refuses to overwrite an existing one."""
    file = folder / PROJECT_FILE
    if file.exists():
        raise FileExistsError(file)
    # A JSON string is a valid TOML basic string (escapes Windows backslashes).
    file.write_text(TEMPLATE.format(target=json.dumps(target)), encoding="utf-8")
    return file


def global_out_dir() -> Path | None:
    """[export] out_dir from the user's config.toml, if set."""
    cfg = paths.config_dir() / "config.toml"
    if not cfg.is_file():
        return None
    try:
        raw = _read_toml(cfg).get("export", {}).get("out_dir")
    except (OSError, tomllib.TOMLDecodeError, AttributeError):
        return None  # a broken config.toml must never stop a download
    return Path(raw).expanduser() if isinstance(raw, str) and raw.strip() else None
