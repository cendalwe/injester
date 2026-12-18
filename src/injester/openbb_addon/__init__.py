"""OpenBB add-on: OpenBB's data providers, through OpenBB itself.

OpenBB is installed in its own environment (not inJester's) and runs as a separate
program: inJester sends it a command as JSON and saves the rows it answers with. No
OpenBB code is part of inJester. Off until `injester setup openbb`, where the user
accepts the notice below.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from injester import paths, secrets, settings
from injester.openbb_addon.runner import valid
from injester.sources.common import SourceError

REPO = "https://github.com/OpenBB-finance/OpenBB"
PACKAGE = "openbb"
PYTHONS = ">=3.10,<3.14"  # what OpenBB's extensions are built for
NOTICE_VERSION = 1
NOTICE = f"""\
OpenBB ({REPO}), by OpenBB Inc. and its contributors, is a separate open-source
project that brings hundreds of financial and economic data providers under one
interface. The credit for it is theirs: inJester only runs it for you.

inJester contains no OpenBB code. This add-on installs OpenBB in its own folder
(about 900 MB, with Python 3.10 to 3.13) and runs it as a separate program.

Licenses: OpenBB is Apache-2.0, like inJester. Some optional OpenBB provider
extensions you may add yourself (yfinance, FMP, Polygon, Intrinio, Tiingo, …) are
AGPL-3.0: they live in OpenBB's folder and keep their own license. Each data
provider's terms apply to its data.

Keys: inJester gives OpenBB only the keys in your .env whose names match OpenBB's
own credentials (FRED_API_KEY becomes fred_api_key)."""

GATE = "OpenBB is an add-on, off by default: run  injester setup openbb  (or /setup openbb)"
KEY_NAME = re.compile(r"^[A-Z][A-Z0-9_]*_(API_KEY|APP_TOKEN|TOKEN)$")


# ---- settings -------------------------------------------------------------------------


def accepted() -> bool:
    value = settings.section("addons").get("openbb")
    return isinstance(value, str) and f"(notice {NOTICE_VERSION})" in value


def accept() -> None:
    stamp = f"accepted {date.today().isoformat()} (notice {NOTICE_VERSION})"
    settings.set_option("addons", "openbb", json.dumps(stamp))


def env_dir() -> Path:
    return paths.data_dir() / "openbb"


def python() -> Path:
    bin_dir = "Scripts" if os.name == "nt" else "bin"
    exe = "python.exe" if os.name == "nt" else "python"
    return env_dir() / bin_dir / exe


def installed() -> bool:
    return python().is_file()


def require() -> None:
    if not accepted():
        raise SourceError(GATE)
    if not installed():
        raise SourceError(f"OpenBB isn't installed in {env_dir()}: run  injester setup openbb")


# ---- install ----------------------------------------------------------------------------


def install_steps() -> list[tuple[str, list[str]]]:
    """Commands that create OpenBB's own environment and install OpenBB into it."""
    uv = shutil.which("uv")
    env = str(env_dir())
    if uv:
        return [
            (
                "Creating OpenBB's own environment",
                [uv, "venv", "--quiet", "--allow-existing", "--python", PYTHONS, env],
            ),
            (
                "Installing OpenBB (about 900 MB, once)",
                [uv, "pip", "install", "--python", str(python()), PACKAGE],
            ),
        ]
    return [
        ("Creating OpenBB's own environment", [sys.executable, "-m", "venv", env]),
        (
            "Installing OpenBB (about 900 MB, once)",
            [str(python()), "-m", "pip", "install", PACKAGE],
        ),
    ]


NO_PYTHON = (
    "OpenBB needs Python 3.10 to 3.13, and none was found. Install one with  "
    "uv python install 3.12  and run  injester setup openbb  again."
)


def python_ok() -> bool:
    """Without uv, the venv uses inJester's own Python: it must suit OpenBB."""
    return bool(shutil.which("uv")) or (3, 10) <= sys.version_info[:2] < (3, 14)


# ---- calls --------------------------------------------------------------------------------


def keys() -> dict[str, str]:
    """The .env keys OpenBB may use: names like FRED_API_KEY or CFTC_APP_TOKEN. The runner
    keeps only those matching OpenBB's credential fields."""
    out = {}
    for name in secrets.names():
        if KEY_NAME.match(name):
            value = secrets.get(name)
            if value:
                out[name] = value
    return out


def call(request: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
    """Run the bridge in OpenBB's environment with one request; returns its answer. No
    time limit by default (a large download can take long); Ctrl-C stops it."""
    require()
    runner = Path(__file__).with_name("runner.py")
    paths.cache_dir().mkdir(parents=True, exist_ok=True)
    fd, answer_path = tempfile.mkstemp(prefix="openbb-", suffix=".json", dir=paths.cache_dir())
    os.close(fd)
    answer_file = Path(answer_path)
    try:
        try:
            done = subprocess.run(
                [str(python()), "-I", str(runner)],
                input=json.dumps({**request, "out": str(answer_file)}),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise SourceError(f"OpenBB didn't answer within {timeout} s") from exc
        except OSError as exc:
            raise SourceError(f"OpenBB couldn't start: {exc}") from exc
        try:
            answer = json.loads(answer_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            tail = (done.stderr or done.stdout or "").strip().splitlines()[-3:]
            raise SourceError(
                secrets.redact("OpenBB stopped without an answer: " + " ".join(tail))
            ) from None
    finally:
        answer_file.unlink(missing_ok=True)
    if not isinstance(answer, dict):
        raise SourceError("OpenBB's answer wasn't understood")
    if answer.get("error"):
        raise SourceError(secrets.redact("OpenBB: " + str(answer["error"])))
    return answer


def commands() -> dict[str, list[str]]:
    """Every command OpenBB offers, with the providers behind each."""
    found = call({"action": "commands"}).get("commands") or {}
    return {str(k): [str(p) for p in v] for k, v in found.items() if valid(str(k))}


def search(found: dict[str, list[str]], words: str) -> list[tuple[str, list[str]]]:
    """Commands whose name or providers hold every word."""
    want = [w.lower() for w in words.replace(".", " ").split()]
    out = []
    for cmd, providers in sorted(found.items()):
        text = f"{cmd.replace('.', ' ').replace('_', ' ')} {cmd} {' '.join(providers)}".lower()
        if all(w in text for w in want):
            out.append((cmd, providers))
    return out


def fetch(command: str, params: dict[str, Any], notes: list[str] | None = None) -> list[dict]:
    """Run one OpenBB command; its rows."""
    if not valid(command):
        raise SourceError(
            f"{command!r} isn't an OpenBB command (like federal_reserve.treasury_rates)"
        )
    answer = call({"action": "run", "command": command, "params": params, "keys": keys()})
    if notes is not None:
        notes += [f"OpenBB: {w}" for w in answer.get("warnings") or []]
    rows = answer.get("rows") or []
    return [r if isinstance(r, dict) else {"value": r} for r in rows]
