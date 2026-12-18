"""Torrent links: magnet URIs, .torrent URLs and local .torrent files.

Links are checked strictly before they reach a torrent client's command line:
nothing that could be read as an option (a leading "-"), no whitespace or
control characters, and only magnet:, http(s): or an existing .torrent file.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

_HEX40 = re.compile(r"[0-9a-fA-F]{40}")
_B32 = re.compile(r"[A-Za-z2-7]{32}")
_BTMH = re.compile(r"1220[0-9a-fA-F]{64}")  # BitTorrent v2: multihash sha2-256
_UNSAFE = re.compile(r"[\s\x00-\x1f\x7f]")


class LinkError(ValueError):
    """A link that isn't a torrent link inJester will pass on; the message says why."""


@dataclass(frozen=True)
class Link:
    text: str  # what goes to the client, unchanged
    kind: str  # "magnet", "url" or "file"
    info_hash: str = ""  # lowercase hex (v1) or the v2 multihash; "" for url/file
    name: str = ""  # the magnet's dn, if any
    trackers: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        if self.name:
            return self.name
        if self.info_hash:
            return self.info_hash[:12]
        return Path(urlsplit(self.text).path).stem or "torrent"


def looks_like(text: str) -> bool:
    """Is this meant as a torrent link (so it goes to the torrent add-on)?"""
    t = text.strip().strip('"').strip("'")
    if t.lower().startswith("magnet:"):
        return True
    path = urlsplit(t).path if re.match(r"^https?://", t, re.I) else t
    return path.lower().endswith(".torrent")


def parse(text: str) -> Link:
    t = text.strip().strip('"').strip("'")
    if not t:
        raise LinkError("The link is empty.")
    if _UNSAFE.search(t):
        raise LinkError("The link has spaces or control characters; paste it as one piece.")
    if t.startswith("-"):
        raise LinkError("A link can't start with '-'.")
    low = t.lower()
    if low.startswith("magnet:"):
        return _magnet(t)
    if re.match(r"^https?://[^/\s]+", t, re.I):
        if not urlsplit(t).path.lower().endswith(".torrent"):
            raise LinkError("A web link must point to a .torrent file.")
        return Link(t, "url")
    p = Path(t).expanduser()
    if p.suffix.lower() == ".torrent":
        if not p.is_file():
            raise LinkError(f"{p} doesn't exist.")
        return Link(str(p.resolve()), "file")
    raise LinkError("Use a magnet:? link, a link to a .torrent file, or a .torrent file path.")


def _magnet(t: str) -> Link:
    if not t.lower().startswith("magnet:?"):
        raise LinkError("A magnet link starts with magnet:?")
    query = parse_qs(t[len("magnet:?") :], keep_blank_values=True)
    hashes = []
    for xt in query.get("xt", []):
        low = xt.lower()
        if low.startswith("urn:btih:"):
            h = xt[9:]
            if _HEX40.fullmatch(h):
                hashes.append(h.lower())
            elif _B32.fullmatch(h):
                hashes.append(base64.b32decode(h.upper()).hex())
            else:
                raise LinkError("The magnet's btih hash should be 40 hex or 32 base32 characters.")
        elif low.startswith("urn:btmh:"):
            if not _BTMH.fullmatch(xt[9:]):
                raise LinkError("The magnet's btmh hash isn't a valid v2 hash.")
            hashes.append(xt[9:].lower())
    if not hashes:
        raise LinkError("This magnet has no BitTorrent hash (xt=urn:btih:…).")
    name = (query.get("dn") or [""])[0]
    return Link(t, "magnet", hashes[0], name, query.get("tr", []))
