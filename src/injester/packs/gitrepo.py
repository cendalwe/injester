"""Read packs from any public git server (GitLab, Bitbucket, Azure DevOps, Codeberg…).

A shallow, blobless fetch of one commit into a temporary folder: the file list comes
down, file contents don't. Only the `*.injester.toml` files are then read (git fetches
each one on demand), and the folder is deleted when done, also after an error.

git runs with no user or system config, no credential helpers, no prompts and no
hooks, over https only: a private repo fails at once instead of asking for a password.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from injester.packs.remote import PRIVATE_NOTE, STOPPED, Found, RemoteError, Spec
from injester.packs.verify import SUFFIX

PROTOCOLS = ("https",)  # tests add "file"
TIMEOUT = 300  # seconds per git command: only a guard against a server that hangs


def _env(tmp: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "",
            "SSH_ASKPASS": "",
            "GCM_INTERACTIVE": "never",
            "HOME": str(tmp),  # no ~/.gitconfig, ~/.git-credentials or ~/.netrc
        }
    )
    return env


def _config() -> list[str]:
    allowed = [f"protocol.{p}.allow=always" for p in PROTOCOLS]
    out = []
    for c in [
        "credential.helper=",
        "core.askPass=",
        "core.hooksPath=" + os.devnull,
        "protocol.allow=never",
        *allowed,
        "advice.detachedHead=false",
    ]:
        out += ["-c", c]
    return out


def _git(args: list[str], cwd: Path, tmp: Path, text: bool = True) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["git", *_config(), *args],
            cwd=cwd,
            env=_env(tmp),
            capture_output=True,
            text=text,
            encoding="utf-8" if text else None,  # not the locale's (cp1252 on Windows)
            errors="replace" if text else None,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RemoteError(
            "Reading packs from this server needs git, which isn't installed. "
            "GitHub repos and web addresses work without it."
        ) from exc
    except KeyboardInterrupt:  # Ctrl-C: fetch()'s finally still deletes the temp folder
        raise RemoteError(STOPPED) from None
    except subprocess.TimeoutExpired as exc:
        raise RemoteError(
            f"git didn't answer for {TIMEOUT // 60} minutes; nothing was read"
        ) from exc


def _fail(repo: str, ref: str, stderr: str) -> RemoteError:
    low = stderr.lower()
    if "couldn't find remote ref" in low or "not our ref" in low or "unadvertised" in low:
        return RemoteError(f"{repo} has no branch, tag or commit named {ref!r}")
    if "not supported" in low and "protocol" in low or "transport" in low and "not allowed" in low:
        return RemoteError(f"Use the repo's https:// address ({repo} isn't https)")
    if "could not resolve host" in low or "connection" in low and "fail" in low:
        return RemoteError(f"Couldn't reach {repo}: check the address and your connection")
    return RemoteError(f"Couldn't read {repo}: {PRIVATE_NOTE}")


def default_branch(repo: str, work: Path, tmp: Path) -> str:
    res = _git(["ls-remote", "--symref", repo, "HEAD"], work, tmp)
    if res.returncode != 0:
        raise _fail(repo, "HEAD", res.stderr)
    m = re.search(r"^ref: refs/heads/(\S+)\s+HEAD", res.stdout, re.M)
    return m.group(1) if m else "HEAD"


def _writable_retry(func, path, _exc) -> None:
    """git marks its object files read-only, and Windows won't delete those: clear the flag."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def remove_tree(folder: Path) -> None:
    """Delete a clone, read-only git objects included; never raises."""
    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=_writable_retry)
    else:
        shutil.rmtree(folder, onerror=_writable_retry)
    shutil.rmtree(folder, ignore_errors=True)


def fetch(spec: Spec, only: set[str] | None = None) -> list[Found]:
    repo, path = spec.location, spec.path.strip("/")
    tmp = Path(tempfile.mkdtemp(prefix="injester-git-"))
    work = tmp / "repo"
    try:
        work.mkdir()
        res = _git(["init", "-q"], work, tmp)
        if res.returncode != 0:
            raise RemoteError(f"git couldn't start: {res.stderr.strip()[:200]}")
        ref = spec.ref or default_branch(repo, work, tmp)  # the server names the default
        if ref.startswith("-"):
            raise RemoteError(f"{repo}: {ref!r} isn't a branch, tag or commit name")
        for c in (
            ["remote", "add", "origin", repo],
            ["config", "remote.origin.promisor", "true"],
            ["config", "remote.origin.partialclonefilter", "blob:none"],
        ):
            _git(c, work, tmp)
        res = _git(
            [
                "fetch",
                "-q",
                "--depth=1",
                "--filter=blob:none",
                "--no-tags",
                "--end-of-options",
                "origin",
                ref,
            ],
            work,
            tmp,
        )
        if res.returncode != 0:
            raise _fail(repo, ref, res.stderr)
        sha = _git(["rev-parse", "FETCH_HEAD"], work, tmp).stdout.strip()
        names = _git(["ls-tree", "-r", "-z", "--name-only", "FETCH_HEAD"], work, tmp).stdout
        files = [n for n in names.split("\0") if n.endswith(SUFFIX)]
        if only is not None:
            files = [f for f in files if f in only]
        elif path.endswith(SUFFIX):
            files = [f for f in files if f == path]
        elif path:
            files = [f for f in files if f.startswith(path + "/")]
        if not files and only is None:
            where = f"{repo} {path}".strip()
            raise RemoteError(f"No *{SUFFIX} packs in {where}@{ref}")
        out = []
        for f in sorted(files):
            blob = _git(["cat-file", "blob", f"FETCH_HEAD:{f}"], work, tmp, text=False)
            if blob.returncode != 0:
                raise RemoteError(f"Couldn't read {f} from {repo}")
            origin = {"kind": "git", "repo": repo, "path": f, "ref": ref, "commit": sha}
            out.append(Found(blob.stdout, origin, f"{repo} {f}"))
        return out
    finally:
        remove_tree(tmp)
