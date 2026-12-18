"""Merge sources from a verified pack into your sources.toml, and update them later."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from injester.catalog import user_sources

ORIGIN_SKIP = ("group", "code", "origin")


def definition(source: dict[str, Any]) -> dict[str, Any]:
    """A source's definition as a pack states it: without what each machine sets."""
    return {k: v for k, v in source.items() if k not in ORIGIN_SKIP}


def definition_hash(source: dict[str, Any]) -> str:
    text = json.dumps(definition(source), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class Row:
    """One source in a preview."""

    sid: str
    name: str
    kind: str
    routes: int
    hosts: tuple[str, ...]
    level: int | None
    keys: tuple[str, ...]


def _host(url: str) -> str:
    if url.lower().startswith("magnet:"):
        return "magnet"
    return urlsplit(url).hostname or "?"


def row(sid: str, s: dict[str, Any]) -> Row:
    routes = s.get("routes") or {}
    hosts = {_host(r["url"]) for r in routes.values() if r.get("url")}
    if s.get("base_url"):
        hosts.add(_host(s["base_url"]))
    levels = [
        x for x in [s.get("fetch_level")] + [r.get("fetch_level") for r in routes.values()] if x
    ]
    keys = {s.get("key_env")} | {r.get("key_env") for r in routes.values()}
    for spec in [s.get("auth")] + [r.get("auth") for r in routes.values()]:
        if isinstance(spec, dict):
            keys.add(spec.get("key_env"))
    return Row(
        sid,
        s.get("name", sid),
        s.get("type", "api"),
        len(routes),
        tuple(sorted(hosts)),
        max(levels) if levels else None,
        tuple(sorted(k for k in keys if k)),
    )


def target_group(root: str, pack_group: str) -> str:
    return "/".join(p for p in (root.strip("/"), pack_group.strip("/")) if p)


def free_id(sid: str, taken: set[str]) -> str:
    n = 2
    while f"{sid}-{n}" in taken:
        n += 1
    return f"{sid}-{n}"


def write(
    local_id: str,
    source: dict[str, Any],
    group: str,
    origin: dict[str, Any],
    code: str | None = None,
) -> str:
    """Append one source from a pack (group set, origin recorded). Returns its code."""
    body = {k: v for k, v in source.items() if k not in ("routes", "group")}
    if group:
        body["group"] = group
    body["origin"] = {**origin, "hash": definition_hash(source)}
    routes = {k: dict(v) for k, v in (source.get("routes") or {}).items()}
    return user_sources.append(local_id, body, routes, code=code)


# ---- updates --------------------------------------------------------------------------


@dataclass
class Change:
    """What an update would do to one imported source."""

    local_id: str
    code: str
    group: str
    origin: dict[str, Any]
    new: dict[str, Any] | None  # the pack's current definition; None: gone upstream
    edited: bool  # the user changed their copy since the import
    lines: list[str]  # human-readable differences
    risky: list[str]  # differences that matter for safety

    @property
    def same(self) -> bool:
        return self.new is not None and not self.lines


def differences(old: dict[str, Any], new: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(every difference, the ones that matter for safety) between two definitions."""
    lines: list[str] = []
    a, b = definition(old), definition(new)
    ra, rb = a.get("routes") or {}, b.get("routes") or {}
    lines += [f"+ route {r}" for r in rb if r not in ra]
    lines += [f"- route {r}" for r in ra if r not in rb]
    fa = {k: v for k, v in a.items() if k != "routes"}
    fb = {k: v for k, v in b.items() if k != "routes"}
    for k in sorted(set(fa) | set(fb)):
        if fa.get(k) != fb.get(k):
            lines.append(f"~ {k}: {fa.get(k)!r} → {fb.get(k)!r}")
    for r in rb:
        if r in ra:
            for k in sorted(set(ra[r]) | set(rb[r])):
                if ra[r].get(k) != rb[r].get(k):
                    lines.append(f"~ routes.{r}.{k}: {ra[r].get(k)!r} → {rb[r].get(k)!r}")
    risky: list[str] = []
    before, after = row("x", a), row("x", b)
    new_hosts = set(after.hosts) - set(before.hosts)
    if new_hosts:
        risky.append(f"new host(s): {', '.join(sorted(new_hosts))}")
    if (after.level or 0) > (before.level or 0):
        risky.append(f"fetch level raised to {after.level}")
    new_keys = set(after.keys) - set(before.keys)
    if new_keys:
        risky.append(f"new key name(s): {', '.join(sorted(new_keys))}")
    types_a = {a.get("type", "api")} | {r.get("type") for r in ra.values() if r.get("type")}
    types_b = {b.get("type", "api")} | {r.get("type") for r in rb.values() if r.get("type")}
    if types_b != types_a:
        risky.append(f"type changed: {', '.join(sorted(types_a))} → {', '.join(sorted(types_b))}")
    return lines, risky


def imported(selector: str = "") -> dict[str, dict[str, Any]]:
    """Your imported sources (those with an origin), optionally one source or group."""
    raw = user_sources.raw_sources()
    out = {sid: s for sid, s in raw.items() if isinstance(s.get("origin"), dict)}
    if not selector:
        return out
    low = selector.strip().strip("/").lower()
    picked = {
        sid: s
        for sid, s in out.items()
        if sid.lower() == low
        or str(s.get("code", "")).lower() == low
        or f"{s.get('group', '')}/{sid}".strip("/").lower() == low
        or s.get("group", "").lower() == low
        or s.get("group", "").lower().startswith(low + "/")
    }
    return picked


def plan_update(
    local_id: str, local: dict[str, Any], pack: dict[str, Any] | None, commit: str
) -> Change:
    origin = dict(local["origin"])
    edited = definition_hash(local) != origin.get("hash")
    new = None
    if pack is not None:
        new = (pack.get("sources") or {}).get(origin.get("id", local_id))
    origin["commit"] = commit or origin.get("commit", "")
    if new is None:
        return Change(
            local_id, local.get("code", ""), local.get("group", ""), origin, None, edited, [], []
        )
    lines, risky = differences(local, new)
    return Change(
        local_id, local.get("code", ""), local.get("group", ""), origin, new, edited, lines, risky
    )


@contextmanager
def _rewriting():
    """Remove-then-append as one step: sources.toml is restored if anything fails."""
    file = user_sources.path()
    before = file.read_text(encoding="utf-8")
    try:
        yield
    except BaseException:
        file.write_text(before, encoding="utf-8")
        raise


def apply_update(change: Change) -> None:
    """Replace the local copy with the pack's version, keeping its code and group."""
    assert change.new is not None
    with _rewriting():
        user_sources.remove(change.local_id)
        write(change.local_id, change.new, change.group, change.origin, code=change.code)


def record_commit(change: Change) -> None:
    """Up to date: just move the recorded commit forward."""
    raw = user_sources.raw_sources().get(change.local_id)
    if raw is None or raw.get("origin", {}).get("commit") == change.origin.get("commit"):
        return
    origin = {**raw["origin"], "commit": change.origin.get("commit")}
    body = {k: v for k, v in raw.items() if k != "routes" and k != "code"}
    body["origin"] = origin
    routes = raw.get("routes") or {}
    with _rewriting():
        user_sources.remove(change.local_id)
        user_sources.append(change.local_id, body, routes, code=raw.get("code"))
