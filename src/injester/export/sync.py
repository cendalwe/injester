"""Replace a saved file with a new download safely: the new version is written in full
next to the old one, then swapped in with one rename, so the saved file is always
either the complete old version or the complete new one, never a mix.

New data waits in a staging folder in the cache, which is always removed afterwards.
When the content really changed, both versions go to the change history (history.py).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from injester import history, paths, settings

STALE_SECONDS = 6 * 3600  # staging left behind by a killed run


@dataclass
class Stats:
    total: int = 0  # bytes in the new version
    updated: list[Path] = field(default_factory=list)  # files that changed
    same: list[Path] = field(default_factory=list)  # files already identical
    added: list[Path] = field(default_factory=list)
    removed: list[Path] = field(default_factory=list)  # sync = "exact" only
    kept: list[Path] = field(default_factory=list)  # not in the new download, kept
    notes: list[str] = field(default_factory=list)  # e.g. history problems

    @property
    def unchanged(self) -> bool:
        return not (self.updated or self.added or self.removed)


def same_bytes(a: Path, b: Path) -> bool:
    """True when both files hold exactly the same bytes. Not filecmp.cmp: it caches results
    by size and modification time, and two same-size writes within one tick of a coarse
    clock (Windows) look unchanged to it, so a real update would be skipped."""
    if a.stat().st_size != b.stat().st_size:
        return False
    with a.open("rb") as fa, b.open("rb") as fb:
        while True:
            x, y = fa.read(1 << 20), fb.read(1 << 20)
            if x != y:
                return False
            if not x:
                return True


def _swap(target: Path, new: Path) -> None:
    """Copy new beside target (same folder, so the rename is one step), then rename."""
    tmp = target.with_name(f".{target.name}.injester-new")
    try:
        shutil.copyfile(new, tmp)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _history(stats: Stats, step, *args) -> None:
    if not settings.history_on():
        return
    try:
        step(*args)
    except (history.HistoryError, OSError, subprocess.SubprocessError) as exc:
        note = f"Change history not recorded: {exc}"
        if note not in stats.notes:
            stats.notes.append(note)


def replace_file(
    target: Path, new: Path, meta: dict[str, str] | None = None, stats: Stats | None = None
) -> Stats:
    """Make target hold new's content. Identical content: nothing is written or recorded."""
    stats = stats if stats is not None else Stats()
    meta = meta or {}
    stats.total += new.stat().st_size
    if same_bytes(target, new):
        stats.same.append(target)
        return stats
    _history(stats, history.before_replace, target, meta)
    _swap(target, new)
    _history(stats, history.after_replace, target, meta)
    stats.updated.append(target)
    return stats


def sync_dir(old: Path, new: Path, meta: dict[str, str] | None = None) -> Stats:
    """Bring folder old up to date with folder new: changed files are replaced and new
    files move in. Files the new download no longer has are kept (sync = "keep", the
    default) or deleted (sync = "exact")."""
    stats = Stats()
    meta = meta or {}
    fresh = {p.relative_to(new) for p in new.rglob("*") if p.is_file()}
    for rel in sorted(fresh):
        src, dst = new / rel, old / rel
        if dst.is_file():
            replace_file(dst, src, meta, stats)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            stats.total += src.stat().st_size
            shutil.move(src, dst)
            stats.added.append(dst)
    exact = settings.sync_mode() == "exact"
    for p in sorted(old.rglob("*"), reverse=True):  # deepest first, so folders empty out
        rel = p.relative_to(old)
        if p.is_file() and rel not in fresh:
            if p.name.endswith(".injester-new"):
                continue
            if exact:
                _history(stats, history.removed, p, meta)
                p.unlink()
                stats.removed.append(p)
            else:
                stats.kept.append(p)
        elif exact and p.is_dir() and not any(p.iterdir()):
            p.rmdir()
    return stats


def _sweep(base: Path) -> None:
    now = time.time()
    for d in base.iterdir():
        try:
            if now - d.stat().st_mtime > STALE_SECONDS:
                shutil.rmtree(d, ignore_errors=True) if d.is_dir() else d.unlink()
        except OSError:
            continue


@contextmanager
def staging() -> Iterator[Path]:
    """A fresh folder in the cache for one download; removed on success, error or Ctrl-C."""
    base = paths.cache_dir() / "staging"
    base.mkdir(parents=True, exist_ok=True)
    _sweep(base)
    folder = Path(tempfile.mkdtemp(prefix=f"{os.getpid()}-", dir=base))
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)
