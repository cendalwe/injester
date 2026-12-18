"""Where files go, first match wins:

1. --out (or /target set in the shell)
2. target in the project's injester.toml
3. [export] out_dir in the user's config.toml
4. ./out, if it exists
5. ask: create ./out or type a path
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from injester import project
from injester.catalog.models import Item, safe_part

Ask = Callable[[Path], Path]


@dataclass(frozen=True)
class Choice:
    path: Path | None  # None: will ask
    origin: str  # human-readable reason, shown in the shell
    problem: str | None = None  # a mistake in injester.toml worth showing
    file: Path | None = None  # the injester.toml that set it, if any


def configured(explicit: Path | None, cwd: Path) -> Choice:
    if explicit is not None:
        return Choice(explicit.expanduser(), "set for this session")
    proj = project.find(cwd)
    problem = proj.problem if proj else None
    if proj and proj.target:
        return Choice(proj.target, f"from {proj.file.name}", problem, proj.file)
    glob = project.global_out_dir()
    if glob:
        return Choice(glob, "from config.toml", problem)
    if (cwd / "out").is_dir():
        return Choice(cwd / "out", "./out exists", problem)
    return Choice(None, "not set: you'll be asked (or run /init)", problem)


def resolve_root(explicit: Path | None, cwd: Path, ask: Ask) -> Path:
    choice = configured(explicit, cwd)
    root = choice.path if choice.path is not None else ask(cwd).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    return root


def target_file(
    root: Path, item: Item, fmt: str, now: datetime | None = None, label: str = ""
) -> Path:
    """out/<CODE>-<id>/<route>[_<label>]_<timestamp>.<fmt>; label names one run of a range.
    An empty fmt gives a folder name (no trailing dot: Windows drops it, and Python before
    3.14 kept it through with_suffix(""), so folders never matched again)."""
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    folder = root / item.source.folder
    folder.mkdir(parents=True, exist_ok=True)
    middle = f"_{safe_part(label)}" if label else ""
    name = safe_part(item.route.name, "data")
    return folder / f"{name}{middle}_{stamp}{'.' + fmt if fmt else ''}"


STAMP = r"_\d{8}-\d{6}"


def _newest(paths: list[Path]) -> Path | None:
    """The latest of several saves: names end in a sortable timestamp."""
    return max(paths, key=lambda p: p.name) if paths else None


def existing_file(root: Path, item: Item, fmt: str, label: str = "") -> Path | None:
    """An earlier save of this route (and label) in this format, whatever its timestamp."""
    folder = root / item.source.folder
    if not folder.is_dir():
        return None
    middle = f"_{safe_part(label)}" if label else ""
    stem = re.escape(safe_part(item.route.name, "data") + middle)
    pattern = re.compile(rf"^{stem}{STAMP}\.{re.escape(fmt)}$")
    return _newest([p for p in folder.iterdir() if p.is_file() and pattern.match(p.name)])


def existing_run_folder(
    root: Path, item: Item, ranged: bool = False, label: str = ""
) -> Path | None:
    """An earlier download folder of this file route (<route>_<timestamp>/) with files in it.
    A single run's folder holds files at its top; a range's holds one folder per value,
    so the two are never mixed up."""
    folder = root / item.source.folder
    if not folder.is_dir():
        return None
    # \.? : folders saved by earlier versions on Python < 3.14 end in a dot
    middle = f"_{safe_part(label)}" if label else ""
    stem = re.escape(safe_part(item.route.name, "data") + middle)
    pattern = re.compile(rf"^{stem}{STAMP}\.?$")
    return _newest(
        [
            p
            for p in folder.iterdir()
            if p.is_dir() and pattern.match(p.name) and has_files(p) and _layout(p) == ranged
        ]
    )


RANGE_MARK = ".injester-range"
# A range run's folders are named by their values: year-2021, year-2021_state-CA (iterate.label)
LABEL = re.compile(r"^[A-Za-z_]\w*?-[\w.\-]+(_[A-Za-z_]\w*?-[\w.\-]+)*$")


def mark_range(folder: Path) -> None:
    """Mark a folder as a range run's, so it is never mistaken for a single download."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / RANGE_MARK).touch()


def _layout(folder: Path) -> bool:
    """True for a range run's folder, False for a single download's. The mark decides;
    folders from before the mark: one folder per value, named like year-2021."""
    if (folder / RANGE_MARK).exists():
        return True
    children = list(folder.iterdir())
    if any(p.is_file() for p in children):
        return False
    return bool(children) and all(p.is_dir() and LABEL.match(p.name) for p in children)


def has_files(folder: Path) -> bool:
    return folder.is_dir() and any(p.is_file() for p in folder.rglob("*"))
