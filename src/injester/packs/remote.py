"""Where packs come from: a local file, a raw URL, a GitHub repo (through its web API,
no clone) or any other git server (a temporary clone that fetches the file list only).

Public repositories only for now: no tokens are sent anywhere. Nothing is kept on disk;
the shell keeps what it found in memory until it closes.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from injester.packs.verify import SUFFIX, looks_like_text
from injester.sources.common import USER_AGENT

PRIVATE_NOTE = (
    "it doesn't exist, or it's private. Private repos aren't supported yet; support is on the way."
)
GITHUB_API = "https://api.github.com"
GITHUB_RAW = "https://raw.githubusercontent.com"


class RemoteError(Exception):
    pass


class NotFound(RemoteError):
    """The server answered 404."""


@dataclass(frozen=True)
class Spec:
    """What the user typed, understood."""

    kind: str  # file | url | github | git
    location: str  # a path, a URL, "owner/repo", or a git URL
    path: str = ""  # inside the repo: a pack, a folder, or "" for the whole repo
    ref: str = ""  # branch, tag or commit; "" = the default branch

    @property
    def owner(self) -> str:
        """A name for the default import group: community/<owner>."""
        if self.kind == "github":
            return self.location.split("/")[0]
        if self.kind == "git":
            parts = [p for p in urlsplit(self.location).path.split("/") if p]
            return parts[0] if parts else urlsplit(self.location).hostname or "git"
        if self.kind == "url":
            return urlsplit(self.location).hostname or "web"
        return Path(self.location).name.removesuffix(SUFFIX) or "local"


@dataclass
class Found:
    """One pack as fetched: its bytes, where it came from, and its place in the repo."""

    data: bytes
    origin: dict[str, Any] = field(default_factory=dict)  # kind, repo, path, ref, commit
    display: str = ""


GITHUB_SHORT = re.compile(r"^(?P<repo>[\w.-]+/[\w.-]+)(?P<path>/[^@]*)?(?:@(?P<ref>[^@\s]+))?$")
GITHUB_WEB = re.compile(
    r"^https?://(?:www\.)?github\.com/(?P<repo>[\w.-]+/[\w.-]+?)(?:\.git)?"
    r"(?:/(?:tree|blob)/(?P<ref>[^/]+)(?P<path>/.*)?)?/?$"
)
GITHUB_RAW_URL = re.compile(
    r"^https?://raw\.githubusercontent\.com/(?P<repo>[\w.-]+/[\w.-]+)/(?P<ref>[^/]+)(?P<path>/.+)$"
)


def parse_spec(text: str, cwd: Path | None = None) -> Spec:
    t = text.strip().lstrip("@")
    ref = ""
    if "@" in t and t.startswith(("http://", "https://")) and t.rsplit("@", 1)[1].count("/") == 0:
        t, ref = t.rsplit("@", 1)  # https://gitlab.com/a/b.git@v1
    m = GITHUB_RAW_URL.match(t) or GITHUB_WEB.match(t)
    if m:
        return Spec("github", m["repo"], (m["path"] or "").strip("/"), m["ref"] or ref)
    if t.startswith(("http://", "https://")):
        if t.split("?")[0].endswith(SUFFIX):
            return Spec("url", t)
        return Spec("git", t, "", ref)
    if t.startswith(("git@", "ssh://", "git://", "file://")):
        raise RemoteError(
            "Use the repo's https:// address: public repos are read over https only for now."
        )
    local = Path(t).expanduser()
    if not local.is_absolute():
        local = (cwd or Path.cwd()) / local
    if local.exists() or t.endswith(SUFFIX) or t.startswith((".", "/", "~")):
        return Spec("file", str(local))
    m = GITHUB_SHORT.match(t)
    if m:
        return Spec("github", m["repo"], (m["path"] or "").strip("/"), m["ref"] or "")
    raise RemoteError(f"{text!r} isn't a file, a URL or owner/repo")


# ---- fetching bytes ------------------------------------------------------------------


def client() -> httpx.Client:
    return httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=30.0)


LARGE_PACK = 1_000_000  # bytes: only a notice, never a limit
STOPPED = "Stopped: nothing was read, and nothing was imported."


def _large(what: str) -> None:
    from injester.cli.retrieve import console

    console.print(
        f"[yellow]{what} is over 1 MB and still coming (packs are usually a few KB). "
        "Press Ctrl-C to stop.[/]"
    )


def download(http: httpx.Client, url: str, what: str = "") -> bytes:
    """A pack's bytes, stopping at the first chunk that isn't text. No size limit: past
    LARGE_PACK the user is told once, and Ctrl-C stops the download."""
    try:
        with http.stream("GET", url) as resp:
            if resp.status_code == 404:
                raise NotFound(f"Couldn't read {what or url}: {PRIVATE_NOTE}")
            if resp.status_code >= 400:
                raise RemoteError(f"Couldn't read {what or url}: HTTP {resp.status_code}")
            out = bytearray()
            told = False
            for chunk in resp.iter_bytes():
                if not out and not looks_like_text(chunk):
                    raise RemoteError(f"{what or url} isn't a text file, so it can't be a pack")
                out += chunk
                if not told and len(out) > LARGE_PACK:
                    told = True
                    _large(what or url)
    except KeyboardInterrupt:
        raise RemoteError(STOPPED) from None
    return bytes(out)


def content_id(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()[:16]


def fetch(
    spec: Spec, http: httpx.Client | None = None, only: set[str] | None = None
) -> list[Found]:
    """Every pack the spec points at, with its origin (newest version of the ref).
    `only`: in a repo, download just these paths (an update needs no others)."""
    if spec.kind == "file":
        p = Path(spec.location)
        if p.is_dir():
            files = sorted(x for x in p.rglob(f"*{SUFFIX}") if x.is_file())
            if not files:
                raise RemoteError(f"No *{SUFFIX} packs in {p}")
        elif p.is_file():
            files = [p]
        else:
            raise RemoteError(f"{p} doesn't exist")
        out = []
        for f in files:
            data = f.read_bytes()
            origin = {"kind": "file", "path": str(f.resolve()), "commit": content_id(data)}
            out.append(Found(data, origin, str(f)))
        return out
    own = http is None
    http = http or client()
    try:
        if spec.kind == "url":
            data = download(http, spec.location)
            origin = {"kind": "url", "url": spec.location, "commit": content_id(data)}
            return [Found(data, origin, spec.location)]
        if spec.kind == "github":
            from injester.packs import github

            return github.fetch(spec, http, only)
        from injester.packs import gitrepo

        return gitrepo.fetch(spec, only)
    except httpx.HTTPError as exc:
        raise RemoteError(f"Couldn't reach {spec.location}: {exc}") from exc
    finally:
        if own:
            http.close()


def spec_of(origin: dict[str, Any]) -> Spec:
    """The spec that fetches an origin again (at the newest commit of its ref)."""
    kind = origin.get("kind")
    if kind == "file":
        return Spec("file", origin.get("path", ""))
    if kind == "url":
        return Spec("url", origin.get("url", ""))
    if kind == "github":
        return Spec("github", origin.get("repo", ""), origin.get("path", ""), origin.get("ref", ""))
    if kind == "git":
        return Spec("git", origin.get("repo", ""), origin.get("path", ""), origin.get("ref", ""))
    raise RemoteError(f"unknown origin kind {kind!r}")


def describe(origin: dict[str, Any]) -> str:
    """github:owner/repo/path@main#1a2b3c4 and the like, for messages."""
    kind = origin.get("kind", "?")
    if kind in ("file", "url"):
        return f"{kind}:{origin.get('path') or origin.get('url')}"
    where = origin.get("repo", "") + ("/" + origin["path"] if origin.get("path") else "")
    ref = f"@{origin['ref']}" if origin.get("ref") else ""
    commit = f"#{str(origin.get('commit', ''))[:7]}" if origin.get("commit") else ""
    return f"{kind}:{where}{ref}{commit}"
