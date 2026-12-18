"""injester discover: use a repo's packs for this session only, without importing them.

Discovered sources live in memory, with codes C0001, C0002…, under the group
community/<owner>. /search and /get see them like any other source. Nothing is written
to disk: they are gone when the shell closes. Each repo is fetched at most once per
session; `injester import` keeps the ones you want.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from injester.catalog.models import Source
from injester.packs import importer, remote
from injester.packs.verify import load, verify


@dataclass
class Discovered:
    spec: remote.Spec
    sources: list[Source] = field(default_factory=list)
    invalid: dict[str, list[str]] = field(default_factory=dict)  # pack -> errors
    packs: int = 0
    cached: bool = False


_found: dict[tuple[str, str, str, str], Discovered] = {}


def _key(spec: remote.Spec) -> tuple[str, str, str, str]:
    return (spec.kind, spec.location.lower(), spec.path, spec.ref)


def sources() -> list[Source]:
    """Every source discovered this session."""
    return [s for d in _found.values() for s in d.sources]


def clear() -> None:
    _found.clear()


def discover(text: str, cwd=None) -> Discovered:
    from injester.catalog import user_sources

    spec = remote.parse_spec(text, cwd)
    known = _found.get(_key(spec))
    if known is not None:
        return replace(known, cached=True)
    founds = remote.fetch(spec)
    result = Discovered(spec, packs=len(founds))
    group = f"community/{spec.owner}"
    taken = {s.id for s in sources()}
    for f in founds:
        errors = verify(f.data)
        if errors:
            result.invalid[f.display] = errors
            continue
        pack = load(f.data)
        for sid, raw in pack["sources"].items():
            body = dict(raw)
            body["group"] = importer.target_group(group, raw.get("group", ""))
            body["code"] = _next_code_for(result)
            body["origin"] = {**f.origin, "id": sid}
            local_id = importer.free_id(sid, taken) if sid in taken else sid
            parsed = user_sources.parse({"sources": {local_id: body}})
            for s in parsed.sources:
                result.sources.append(replace(s, local=False))
                taken.add(local_id)
    _found[_key(spec)] = result
    return result


def _next_code_for(pending: Discovered) -> str:
    n = sum(len(d.sources) for d in _found.values()) + len(pending.sources) + 1
    return f"C{n:04d}"
