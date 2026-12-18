"""Versions of re-downloaded files, kept in inJester's own local git repository.

Only a file downloaded a second time is recorded (one version has no changes): the
old version first (dated when it was saved), then each new one. The repository is
bare and lives in inJester's state folder, never in your project; nothing is pushed
anywhere. Versions are stored by the file's absolute path, so /check finds them.

Plumbing commands only (hash-object, update-index, commit-tree): no working copy of
your data is made, no user config, hooks or signing are used. A history problem never
breaks a download: it becomes a note.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from injester import paths

NAME, EMAIL = "inJester", "injester@localhost"


class HistoryError(Exception):
    pass


@dataclass(frozen=True)
class Version:
    commit: str
    when: datetime
    kind: str  # first seen | updated | removed
    message: str
    size: int | None  # None: the file was removed in this version

    def field(self, name: str) -> str:
        """A 'name: value' line of the commit message ('' if absent)."""
        for line in self.message.splitlines():
            if line.startswith(f"{name}: "):
                return line.split(": ", 1)[1]
        return ""


def repo_dir() -> Path:
    return paths.state_dir() / "history.git"


def available() -> bool:
    return shutil.which("git") is not None


def key(path: Path) -> str:
    """The file's place in the repository: files/<absolute path>, drive letter kept."""
    p = path.resolve()
    if any(ch in str(p) for ch in "\n\r\0"):
        # git's index input is line based: such a name could add entries for other files
        raise HistoryError(f"a file name with a line break isn't tracked: {p.name!r}")
    parts = [part.replace(":", "").strip("\\/") for part in p.parts]
    return "/".join(["files", *[x for x in parts if x]])


def _env(when: datetime | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # never the user's repo
    env.update(
        GIT_DIR=str(repo_dir()),
        GIT_INDEX_FILE=str(repo_dir() / "index"),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_AUTHOR_NAME=NAME,
        GIT_AUTHOR_EMAIL=EMAIL,
        GIT_COMMITTER_NAME=NAME,
        GIT_COMMITTER_EMAIL=EMAIL,
        GIT_TERMINAL_PROMPT="0",
    )
    if when is not None:
        stamp = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = stamp
    return env


def _git(
    *args: str,
    when: datetime | None = None,
    binary: bool = False,
    check: bool = True,
    stdin: bytes | None = None,
):
    try:
        res = subprocess.run(
            ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "commit.gpgsign=false", *args],
            env=_env(when),
            input=stdin,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise HistoryError(f"git couldn't run: {exc}") from exc
    if check and res.returncode != 0:
        raise HistoryError(res.stderr.decode(errors="replace").strip() or f"git {args[0]} failed")
    return res.stdout if binary else res.stdout.decode(errors="replace").strip()


def _ensure() -> None:
    if not available():
        raise HistoryError("git isn't installed, so change history is off")
    if not (repo_dir() / "HEAD").is_file():
        try:
            repo_dir().parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "init", "--bare", "-q", str(repo_dir())],
                env=_env(),
                capture_output=True,
                check=True,
            )
            (repo_dir() / "description").write_text(
                "inJester: versions of re-downloaded files\n", encoding="utf-8"
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise HistoryError(f"couldn't create the history repository: {exc}") from exc


def _head() -> str | None:
    out = _git("rev-parse", "-q", "--verify", "HEAD", check=False)
    return out or None


def tracked(path: Path) -> bool:
    if not (repo_dir() / "HEAD").is_file() or _head() is None:
        return False
    return bool(_git("ls-tree", "--name-only", "HEAD", "--", key(path), check=False))


def _commit(message: str, when: datetime, stage: list[str] | None, remove: str = "") -> str:
    """Stage (update-index args, or remove one path), then commit the index on top of HEAD."""
    if remove:  # a bare repository has no work tree, so --force-remove refuses: mode 0 removes
        record = f"0 {'0' * 40}\t{remove}\0".encode()
        _git("update-index", "-z", "--index-info", stdin=record)
    else:
        _git("update-index", *(stage or []))
    tree = _git("write-tree")
    head = _head()
    parent = ["-p", head] if head else []
    commit = _git("commit-tree", tree, *parent, "-m", message, when=when)
    _git("update-ref", "HEAD", commit)
    return commit


def _message(kind: str, path: Path, meta: dict[str, str]) -> str:
    lines = [f"{kind}: {path.name}", "", f"kind: {kind}", f"file: {path.resolve()}"]
    lines += [f"{k}: {v}" for k, v in meta.items() if v]
    return "\n".join(lines)


def _record(path: Path, kind: str, meta: dict[str, str], when: datetime) -> str:
    blob = _git("hash-object", "-w", "--no-filters", "--", str(path))
    stage = ["--add", "--cacheinfo", f"100644,{blob},{key(path)}"]
    return _commit(_message(kind, path, meta), when, stage)


def before_replace(path: Path, meta: dict[str, str]) -> None:
    """Called before a saved file is replaced: keep its current version if it isn't kept yet."""
    _ensure()
    if not tracked(path):
        saved = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        _record(path, "first seen", meta, saved)


def after_replace(path: Path, meta: dict[str, str]) -> None:
    """Called once the new version is in place."""
    _record(path, "updated", meta, datetime.now(timezone.utc))


def removed(path: Path, meta: dict[str, str]) -> None:
    """Called before a file the new download no longer has is deleted."""
    before_replace(path, meta)
    _commit(
        _message("removed", path, meta),
        datetime.now(timezone.utc),
        None,
        remove=key(path),
    )


def parse_when(text: str) -> datetime:
    """git's %aI date. It may end in Z, which datetime.fromisoformat reads only from 3.11."""
    t = text.strip()
    return datetime.fromisoformat(t[:-1] + "+00:00" if t.endswith("Z") else t)


def versions(path: Path) -> list[Version]:
    """Every recorded version of this file, oldest first."""
    if not available() or not tracked_ever(path):
        return []
    sep = "\x1e"
    out = _git("log", "--reverse", f"--format=%H%x1f%aI%x1f%B{sep}", "--", key(path))
    result: list[Version] = []
    for chunk in out.split(sep):
        chunk = chunk.strip()
        if not chunk:
            continue
        commit, when, message = chunk.split("\x1f", 2)
        size_out = _git("cat-file", "-s", f"{commit}:{key(path)}", check=False)
        kind = next(
            (ln[6:] for ln in message.splitlines() if ln.startswith("kind: ")),
            "updated",
        )
        result.append(
            Version(
                commit,
                parse_when(when),
                kind,
                message.strip(),
                int(size_out) if size_out.isdigit() else None,
            )
        )
    return result


def tracked_ever(path: Path) -> bool:
    if not (repo_dir() / "HEAD").is_file() or _head() is None:
        return False
    return bool(_git("log", "-1", "--format=%H", "--", key(path), check=False))


def content(version: Version, path: Path) -> bytes:
    """The bytes of the file in that version (b'' when it was removed)."""
    if version.size is None:
        return b""
    return _git("cat-file", "blob", f"{version.commit}:{key(path)}", binary=True)


def size_on_disk() -> int:
    total = 0
    for root, _dirs, files in os.walk(repo_dir()):
        for f in files:
            try:
                total += (Path(root) / f).stat().st_size
            except OSError:
                pass
    return total
