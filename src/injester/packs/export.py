"""injester export: your sources as a clean, shareable `<name>.injester.toml` pack."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from injester.catalog import user_sources
from injester.catalog.models import safe_part
from injester.packs.verify import SUFFIX, verify


class ExportError(Exception):
    pass


@dataclass
class Header:
    name: str
    description: str = ""
    author: str = ""
    homepage: str = ""


def _raw_sources() -> dict[str, dict[str, Any]]:
    file = user_sources.path()
    if not file.is_file():
        raise ExportError("You have no sources yet: add one with /add <url> --to group/source/name")
    data, problem = user_sources._read(file)
    if data is None:
        raise ExportError(problem or f"{file} can't be read")
    raw = data.get("sources") or {}
    return {k: v for k, v in raw.items() if isinstance(v, dict)}


def select(raw: dict[str, dict[str, Any]], what: str) -> tuple[dict[str, dict], str]:
    """The sources to export and the group they are exported from (made relative)."""
    w = what.strip().strip("/")
    if w.lower() == "all":
        return raw, ""
    low = w.lower()
    for sid, s in raw.items():
        path = f"{s.get('group', '')}/{sid}".strip("/").lower()
        if sid.lower() == low or str(s.get("code", "")).lower() == low or path == low:
            return {sid: s}, s.get("group", "")
    chosen = {
        sid: s
        for sid, s in raw.items()
        if s.get("group", "").lower() == low or s.get("group", "").lower().startswith(low + "/")
    }
    if chosen:
        first = next(iter(chosen.values()))["group"]
        return chosen, first[: len(w)]  # the group as it's written in sources.toml
    groups = sorted({s.get("group", "") for s in raw.values() if s.get("group")})
    hint = f" Your groups: {', '.join(groups)}." if groups else ""
    raise ExportError(f"Nothing called {what!r} in your sources.{hint} Or export all.")


def clean(source: dict[str, Any], root: str) -> dict[str, Any]:
    """A source as it goes into a pack: no code, no origin, group relative to the export."""
    out = {k: v for k, v in source.items() if k not in ("code", "origin")}
    group = out.get("group", "")
    if root and (group == root or group.startswith(root + "/")):
        group = group[len(root) :].strip("/")
    if group:
        out["group"] = group
    else:
        out.pop("group", None)
    return out


def _known_secrets(sources: dict[str, dict]) -> set[str]:
    """Key values this machine holds: every value in the .env files, plus the variables
    the exported sources name (a key pasted into a URL must never leave the machine)."""
    import os

    from dotenv import dotenv_values

    from injester import secrets

    values: set[str] = set()
    for f in secrets.env_files():
        if f.is_file():
            values |= {v for v in dotenv_values(f).values() if v and len(v) >= 6}
    names: set[str] = set()

    def collect(d: dict[str, Any]) -> None:
        if isinstance(d.get("key_env"), str):
            names.add(d["key_env"])
        if isinstance(d.get("auth"), dict) and isinstance(d["auth"].get("key_env"), str):
            names.add(d["auth"]["key_env"])

    for s in sources.values():
        collect(s)
        for r in (s.get("routes") or {}).values():
            if isinstance(r, dict):
                collect(r)
    values |= {os.environ[n] for n in names if len(os.environ.get(n, "")) >= 6}
    return values


def _find_secret(value: Any, secrets: set[str], where: str) -> str | None:
    if isinstance(value, str):
        return where if any(s in value for s in secrets) else None
    if isinstance(value, dict):
        for k, v in value.items():
            hit = _find_secret(v, secrets, f"{where}.{k}" if where else str(k))
            if hit:
                return hit
    if isinstance(value, list):
        for n, v in enumerate(value):
            hit = _find_secret(v, secrets, f"{where}[{n}]")
            if hit:
                return hit
    return None


def render(header: Header, sources: dict[str, dict[str, Any]]) -> str:
    v, k = user_sources._toml_value, user_sources._key
    lines = [
        "# An inJester source pack. Import it with:  injester import <this file or its URL>",
        "# Check it before publishing with:  injester verify <this file>",
        "format = 1",
        f"name = {v(header.name)}",
    ]
    for field_name in ("description", "author", "homepage"):
        value = getattr(header, field_name)
        if value:
            lines.append(f"{field_name} = {v(value)}")
    lines += [
        "# The license is your choice. Set has_license = true and put the license here:",
        '# an SPDX id such as "CC0-1.0" or "Apache-2.0", or the full text.',
        "has_license = false",
        '# license = "CC0-1.0"',
    ]
    for sid, s in sources.items():
        lines += ["", f"[sources.{k(sid)}]"]
        lines += [f"{k(key)} = {v(val)}" for key, val in s.items() if key != "routes"]
        for rname, r in (s.get("routes") or {}).items():
            lines += ["", f"[sources.{k(sid)}.routes.{k(rname)}]"]
            lines += [f"{k(key)} = {v(val)}" for key, val in r.items()]
    return "\n".join(lines) + "\n"


def default_name(what: str) -> str:
    w = what.strip().strip("/")
    return "my-sources" if w.lower() == "all" else safe_part(w.replace("/", "-"), "sources")


def export(
    what: str,
    out: Path | None = None,
    header: Header | None = None,
    force: bool = False,
    cwd: Path | None = None,
) -> tuple[Path, int]:
    """Write the pack; returns its path and how many sources it holds."""
    raw = _raw_sources()
    chosen, root = select(raw, what)
    sources = {sid: clean(s, root) for sid, s in chosen.items()}
    secret_at = _find_secret(sources, _known_secrets(chosen), "sources")
    if secret_at:
        raise ExportError(
            f"{secret_at} holds a key value from your .env. Use key_env instead, so the key "
            "stays on this machine; nothing was written."
        )
    name = default_name(what)
    header = header or Header(name=name)
    target = out or (cwd or Path.cwd()) / f"{name.lower()}{SUFFIX}"
    if not target.name.endswith(SUFFIX):
        target = target.with_name(target.name + SUFFIX)
    if target.exists() and not force:
        raise ExportError(f"{target} already exists: choose another name with -o, or --force")
    text = render(header, sources)
    errors = verify(text.encode("utf-8"))
    if errors:  # the export must always be a valid pack
        listing = "\n  ".join(errors[:20])
        raise ExportError(f"These sources can't be shared as they are:\n  {listing}")
    target.write_text(text, encoding="utf-8")
    return target, len(sources)
