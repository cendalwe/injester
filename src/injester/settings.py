"""User settings in config.toml: the fetch level (1-5), proxies, re-download behaviour.

[fetch]
level = 2                      # 1 polite ... 5 maximum; see `injester level`
proxies = ["http://user:pass@host:port"]   # used from level 3 up, rotated

[export]
sync = "keep"                  # or "exact": a re-downloaded folder matches the download
history = true                 # keep versions of re-downloaded files (local git)

INJESTER_FETCH_LEVEL in the environment overrides the file (handy for scripts).
Reading never raises: a mistake becomes a message and the default is used.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from injester import paths

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

DEFAULT_LEVEL = 2
MIN_LEVEL, MAX_LEVEL = 1, 5
ENV_LEVEL = "INJESTER_FETCH_LEVEL"

SECTION_COMMENT = (
    "# How hard inJester tries to fetch pages, 1 (polite) to 5 (maximum).\n"
    "# See `injester level`. You are responsible for how you crawl the URLs you add.\n"
)


def config_file() -> Path:
    return paths.config_dir() / "config.toml"


def _read() -> tuple[dict[str, Any], str | None]:
    file = config_file()
    if not file.is_file():
        return {}, None
    try:
        with file.open("rb") as f:
            return tomllib.load(f), None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return {}, f"{file} has a mistake: {exc}"


def parse_level(value: Any) -> int | None:
    """A level from user input or a file, or None if it isn't 1-5."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, int) and MIN_LEVEL <= value <= MAX_LEVEL:
        return value
    return None


def level_and_problem() -> tuple[int, str | None]:
    env = os.environ.get(ENV_LEVEL)
    if env:
        level = parse_level(env)
        if level is None:
            return DEFAULT_LEVEL, f"{ENV_LEVEL}={env!r} isn't 1-5; using {DEFAULT_LEVEL}"
        return level, None
    data, problem = _read()
    if problem:
        return DEFAULT_LEVEL, problem
    fetch = data.get("fetch", {})
    raw = fetch.get("level", DEFAULT_LEVEL) if isinstance(fetch, dict) else DEFAULT_LEVEL
    level = parse_level(raw)
    if level is None:
        return DEFAULT_LEVEL, f"[fetch] level = {raw!r} in config.toml isn't 1-5; using 2"
    return level, None


def fetch_level() -> int:
    return level_and_problem()[0]


def level_origin() -> str:
    return "INJESTER_FETCH_LEVEL" if os.environ.get(ENV_LEVEL) else "config.toml"


def proxies() -> list[str]:
    data, _ = _read()
    fetch = data.get("fetch", {})
    value = fetch.get("proxies", []) if isinstance(fetch, dict) else []
    if isinstance(value, str):
        value = [value]
    return [p for p in value if isinstance(p, str) and p.strip()] if isinstance(value, list) else []


def set_fetch_level(level: int) -> Path:
    """Write [fetch] level = N to config.toml, keeping everything else as it is."""
    if parse_level(level) is None:
        raise ValueError(f"The fetch level must be a whole number from 1 to 5, got {level!r}")
    return set_option("fetch", "level", str(level), SECTION_COMMENT)


def section(name: str) -> dict[str, Any]:
    """A [section] of config.toml ({} when missing or broken)."""
    data, _ = _read()
    value = data.get(name, {})
    return value if isinstance(value, dict) else {}


def set_option(name: str, key: str, literal: str, comment: str = "") -> Path:
    """Write `key = literal` under [name] in config.toml, keeping everything else.
    literal is already TOML (e.g. '3' or '"text"')."""
    file = config_file()
    before = file.read_text(encoding="utf-8") if file.is_file() else ""
    if before:
        try:
            tomllib.loads(before)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"{file} has a mistake; fix it first: {exc}") from exc
    lines = before.splitlines()
    header = next((i for i, ln in enumerate(lines) if ln.strip() == f"[{name}]"), None)
    if header is None:
        sep = "\n" if before and not before.endswith("\n\n") else ""
        if before and not before.endswith("\n"):
            sep = "\n\n"
        text = before + sep + f"[{name}]\n" + comment + f"{key} = {literal}\n"
    else:
        end = next(
            (i for i in range(header + 1, len(lines)) if lines[i].lstrip().startswith("[")),
            len(lines),
        )
        pattern = rf"\s*{re.escape(key)}\s*="
        at = next((i for i in range(header + 1, end) if re.match(pattern, lines[i])), None)
        if at is None:
            lines.insert(header + 1, f"{key} = {literal}")
        else:
            lines[at] = f"{key} = {literal}"
        text = "\n".join(lines) + "\n"
    tomllib.loads(text)  # never write a file that wouldn't load
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return file


# ---- what happens to a saved file when it is downloaded again ------------------

SYNC_MODES = ("keep", "exact")
DEFAULT_SYNC = "keep"
SYNC_COMMENT = (
    '# sync = "keep": a re-download keeps files the new download no longer has.\n'
    '# sync = "exact": the folder matches the new download exactly (deletes them).\n'
    "# history = true: keep every version of re-downloaded files to report changes.\n"
)


def sync_mode() -> str:
    value = section("export").get("sync", DEFAULT_SYNC)
    return value if value in SYNC_MODES else DEFAULT_SYNC


def history_on() -> bool:
    value = section("export").get("history", True)
    return value if isinstance(value, bool) else True


def set_sync_mode(mode: str) -> Path:
    if mode not in SYNC_MODES:
        raise ValueError(f"sync is keep or exact, got {mode!r}")
    return set_option("export", "sync", f'"{mode}"', SYNC_COMMENT)


def set_history(on: bool) -> Path:
    return set_option("export", "history", "true" if on else "false", SYNC_COMMENT)
