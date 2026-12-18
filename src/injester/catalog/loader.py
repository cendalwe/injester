"""Load the catalog: the synced copy in the cache if present, else the bundled snapshot."""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Any

from injester import paths
from injester.catalog.models import Item, Route, Source


def _cached_path() -> Path:
    return paths.cache_dir() / "catalog.json"


def load_raw() -> dict[str, Any]:
    cached = _cached_path()
    if cached.is_file():
        return json.loads(cached.read_text(encoding="utf-8"))
    bundled = resources.files("injester.data").joinpath("catalog.json")
    return json.loads(bundled.read_text(encoding="utf-8"))


def parse(raw: dict[str, Any]) -> list[Source]:
    sources = []
    for s in raw.get("sources", []):
        routes = {
            name: Route(name=name, **{k: v for k, v in r.items()})
            for name, r in s.get("routes", {}).items()
        }
        fields = {k: v for k, v in s.items() if k != "routes"}
        sources.append(Source(routes=routes, **fields))
    return sources


def load() -> list[Source]:
    """The bundled/synced catalog plus your own sources from sources.toml."""
    from injester.catalog import user_sources
    from injester.packs import discover

    return parse(load_raw()) + user_sources.load().sources + discover.sources()


def items(sources: list[Source]) -> list[Item]:
    return [Item(s, r) for s in sources for r in s.routes.values()]


def find(sources: list[Source], code: str) -> Source | None:
    code = code.upper()
    return next((s for s in sources if s.code.upper() == code or s.id == code.lower()), None)


def resolve(sources: list[Source], text: str) -> tuple[Source | None, str | None]:
    """A source (and maybe a route) from "PA0001", "bls", "USA/bls" or
    "USA/bls/qcew". Paths and ids are matched without regard to case."""
    text = text.strip().strip("/")

    def match(t: str) -> Source | None:
        low = t.lower()
        return find(sources, t) or next((s for s in sources if s.path.lower() == low), None)

    source = match(text)
    if source:
        return source, None
    head, _, last = text.rpartition("/")
    if head:
        source = match(head)
        if source:
            return source, last
    return None, None


def in_group(sources: list[Source], group: str) -> list[Source]:
    """Sources in a group or below it, e.g. "USA" also finds "USA/CA"."""
    g = group.strip().strip("/").lower()
    return [
        s
        for s in sources
        if s.group and (s.group.lower() == g or s.group.lower().startswith(g + "/"))
    ]
