"""The source-pack verifier: check a whole `*.injester.toml` before anything reads it.

A pack is accepted only when verify() returns no errors: all or nothing. Three layers,
each one only when the one before it passed:

1. bytes   UTF-8 text, no NUL or control bytes, valid TOML
2. schema  a known format version, only known keys, each with the right type
3. rules   safe names, http(s) links (magnets only for torrents), known types, levels
           1-5, key_env names, no key values, well-formed placeholders and ranges

A pack is data only: nothing in it is ever executed.
"""

from __future__ import annotations

import re
import string
from dataclasses import fields
from typing import Any

from injester.catalog.models import TYPES, Route, Source, safe_part
from injester.openbb_addon.runner import valid as valid_command

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

SUFFIX = ".injester.toml"
FORMATS = (1,)
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
SECRET_NAME = re.compile(r"(?i)(api[_-]?key|apikey|token|secret|password|passwd|access[_-]?key)")
AUTH_TYPES = ("none", "bearer", "header", "query", "basic", "google")  # google: coming
KAGGLE = re.compile(r"^[\w.-]+/[\w.-]+$")  # also a Hugging Face "owner/name"
TRANSFORMS = ("nested_series", "columns", "lists", "values", "public_apis")

HEADER_TYPES: dict[str, type | tuple[type, ...]] = {
    "format": int,
    "name": str,
    "description": str,
    "author": str,
    "homepage": str,
    "has_license": bool,
    "license": str,
    "sources": dict,
}
# Never in a pack: machine-specific (code, origin) or set by inJester (id, local, routes).
SOURCE_SKIP = {"code", "id", "local", "routes", "origin"}


def _kind(annotation: str) -> type | tuple[type, ...]:
    """The TOML type of a dataclass field, from its annotation."""
    a = str(annotation)
    if a == "Any":
        return (str, dict)  # auth: "none" or a table
    for name, t in (("dict", dict), ("list", list), ("bool", bool), ("int", int)):
        if a.startswith(name) or f"| {name}" in a:
            return t
    return str


SOURCE_TYPES = {f.name: _kind(f.type) for f in fields(Source) if f.name not in SOURCE_SKIP}
ROUTE_TYPES = {f.name: _kind(f.type) for f in fields(Route) if f.name != "name"}


def _type_name(t: type | tuple[type, ...]) -> str:
    names = {str: "text", int: "a whole number", bool: "true or false", dict: "a table"}
    names[list] = "a list"
    if isinstance(t, tuple):
        return " or ".join(names[x] for x in t)
    return names[t]


def _is(value: Any, t: type | tuple[type, ...]) -> bool:
    if isinstance(value, bool) and t is int:
        return False  # TOML booleans aren't numbers here
    return isinstance(value, t)


# ---- layer 1: bytes --------------------------------------------------------------


def looks_like_text(chunk: bytes) -> bool:
    """Used while downloading: stop at the first chunk that can't be a pack."""
    if b"\x00" in chunk:
        return False
    try:
        text = chunk.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        if exc.start < len(chunk) - 4:  # not just a character cut at the chunk's end
            return False
        text = chunk[: exc.start].decode("utf-8")
    return not CONTROL.search(text)


def _bytes(data: bytes) -> tuple[dict[str, Any] | None, list[str]]:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, [f"not UTF-8 text (byte {exc.start})"]
    bad = CONTROL.search(text)
    if bad:
        line = text.count("\n", 0, bad.start()) + 1
        return None, [f"line {line}: a control character (0x{ord(bad.group()):02x}) isn't allowed"]
    try:
        return tomllib.loads(text), []
    except tomllib.TOMLDecodeError as exc:
        return None, [f"not valid TOML: {exc}"]


# ---- layer 2: schema -------------------------------------------------------------


def _schema(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for key, value in data.items():
        if key not in HEADER_TYPES:
            errors.append(f"{key}: unknown key (a pack has {', '.join(HEADER_TYPES)})")
        elif not _is(value, HEADER_TYPES[key]):
            errors.append(f"{key}: should be {_type_name(HEADER_TYPES[key])}")
    if "format" not in data:
        errors.append("format: missing (add format = 1 at the top)")
    elif _is(data["format"], int) and data["format"] not in FORMATS:
        errors.append(
            f"format: version {data['format']} isn't known to this inJester "
            f"(it reads {', '.join(map(str, FORMATS))}); update inJester"
        )
    sources = data.get("sources")
    if not isinstance(sources, dict) or not sources:
        if "sources" not in data or isinstance(sources, dict):
            errors.append("sources: no sources (add [sources.<id>] tables)")
        return errors
    for sid, raw in sources.items():
        where = f"sources.{sid}"
        if not isinstance(raw, dict):
            errors.append(f"{where}: should be a table")
            continue
        for key, value in raw.items():
            if key == "routes":
                continue
            if key == "code":
                errors.append(f"{where}.code: codes are local to each machine; remove it")
            elif key not in SOURCE_TYPES:
                errors.append(f"{where}.{key}: unknown key")
            elif not _is(value, SOURCE_TYPES[key]):
                errors.append(f"{where}.{key}: should be {_type_name(SOURCE_TYPES[key])}")
        routes = raw.get("routes")
        if not isinstance(routes, dict) or not routes:
            errors.append(f"{where}.routes: no routes (add [{where}.routes.<name>])")
            continue
        for rname, rraw in routes.items():
            rwhere = f"{where}.routes.{rname}"
            if not isinstance(rraw, dict):
                errors.append(f"{rwhere}: should be a table")
                continue
            for key, value in rraw.items():
                if key not in ROUTE_TYPES:
                    errors.append(f"{rwhere}.{key}: unknown key")
                elif not _is(value, ROUTE_TYPES[key]):
                    errors.append(f"{rwhere}.{key}: should be {_type_name(ROUTE_TYPES[key])}")
    return errors


# ---- layer 3: rules ----------------------------------------------------------------


def _name(value: str, where: str, errors: list[str], what: str = "name") -> None:
    if not value or safe_part(value, "") != value:
        errors.append(f"{where}: {value!r} isn't a safe {what} (letters, digits, . - _ only)")


def _link(url: str, kind: str, where: str, errors: list[str]) -> None:
    u = url.strip()
    if kind == "torrent" and (u.lower().startswith("magnet:?") or re.match(r"^https?://", u, re.I)):
        return
    if not re.match(r"^https?://[^\s/]+", u, re.I):
        errors.append(f"{where}: not an http(s) link")


def _placeholders(template: str, where: str, errors: list[str]) -> None:
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as exc:
        errors.append(f"{where}: broken {{placeholder}}: {exc}")
        return
    for _, name, spec, conv in parsed:
        if name is None:
            continue
        if not name.isidentifier() or spec or conv:
            errors.append(f"{where}: placeholder {{{name}}} should be a plain name like {{year}}")


def _secret_values(params: dict[str, Any], where: str, errors: list[str]) -> None:
    for k, v in params.items():
        if SECRET_NAME.search(str(k)) and isinstance(v, str) and v and "{" not in v:
            errors.append(f"{where}.{k}: looks like a key value; use key_env and keep it in .env")


def _auth(spec: Any, where: str, errors: list[str]) -> None:
    if isinstance(spec, str):
        if spec != "none":
            errors.append(f'{where}: should be "none" or a table like {{ type = "bearer" }}')
        return
    kind = spec.get("type", "bearer")
    if kind not in AUTH_TYPES:
        errors.append(f"{where}.type: should be one of {', '.join(AUTH_TYPES)}")
    for k, v in spec.items():
        if k not in ("type", "name", "key_env"):
            errors.append(f"{where}.{k}: unknown key (auth has type, name, key_env)")
        elif not isinstance(v, str):
            errors.append(f"{where}.{k}: should be text")
    env = spec.get("key_env")
    if isinstance(env, str) and not ENV_NAME.match(env):
        errors.append(f"{where}.key_env: {env!r} isn't an environment variable name")


def _rules(data: dict[str, Any]) -> list[str]:
    from injester import iterate

    errors: list[str] = []
    for sid, raw in data["sources"].items():
        where = f"sources.{sid}"
        _name(sid, where, errors, "source id")
        group = raw.get("group", "")
        for part in group.split("/") if group else []:
            _name(part, f"{where}.group", errors, "group")
        stype = raw.get("type", "api")
        if stype not in TYPES:
            errors.append(f"{where}.type: should be one of {', '.join(TYPES)}")
        if raw.get("base_url"):
            _link(raw["base_url"], stype, f"{where}.base_url", errors)
        level = raw.get("fetch_level")
        if level is not None and not 1 <= level <= 5:
            errors.append(f"{where}.fetch_level: should be 1 to 5")
        env = raw.get("key_env")
        if env is not None and not ENV_NAME.match(env):
            errors.append(f"{where}.key_env: {env!r} isn't an environment variable name")
        if "auth" in raw:
            _auth(raw["auth"], f"{where}.auth", errors)
        for rname, r in raw["routes"].items():
            rwhere = f"{where}.routes.{rname}"
            _name(rname, rwhere, errors, "route name")
            kind = r.get("type", stype)
            if "type" in r and kind not in TYPES:  # an inherited bad type is reported once
                errors.append(f"{rwhere}.type: should be one of {', '.join(TYPES)}")
            if r.get("url"):
                _link(r["url"], kind, f"{rwhere}.url", errors)
                _placeholders(r["url"], f"{rwhere}.url", errors)
            if r.get("path"):
                if not r["path"].startswith("/"):
                    errors.append(f"{rwhere}.path: should start with / (it's added to base_url)")
                _placeholders(r["path"], f"{rwhere}.path", errors)
            if kind in ("kaggle", "huggingface"):
                if not KAGGLE.match(r.get("dataset") or ""):
                    shape = "owner/slug" if kind == "kaggle" else "owner/name"
                    errors.append(f'{rwhere}.dataset: needs dataset = "{shape}"')
            elif kind != "openbb" and not (r.get("url") or (raw.get("base_url") and r.get("path"))):
                errors.append(f"{rwhere}: needs a url")
            if (
                kind == "gsheets"
                and r.get("url")
                and "docs.google.com/spreadsheets/" not in r["url"]
            ):
                errors.append(
                    f"{rwhere}.url: not a Google Sheets link (docs.google.com/spreadsheets/…)"
                )
            if kind == "openbb" and not valid_command(r.get("command") or ""):
                errors.append(f'{rwhere}.command: needs an OpenBB command, like "oecd.gdp_nominal"')
            if r.get("file") is not None and ("/" in r["file"] or "\\" in r["file"]):
                errors.append(f"{rwhere}.file: a file name inside the download, not a path")
            if r.get("transform") is not None and r["transform"] not in TRANSFORMS:
                errors.append(f"{rwhere}.transform: should be one of {', '.join(TRANSFORMS)}")
            rlevel = r.get("fetch_level")
            if rlevel is not None and not 1 <= rlevel <= 5:
                errors.append(f"{rwhere}.fetch_level: should be 1 to 5")
            renv = r.get("key_env")
            if renv is not None and not ENV_NAME.match(renv):
                errors.append(f"{rwhere}.key_env: {renv!r} isn't an environment variable name")
            if "auth" in r:
                _auth(r["auth"], f"{rwhere}.auth", errors)
            params = r.get("params", {})
            _secret_values(params, f"{rwhere}.params", errors)
            for k, v in params.items():
                if isinstance(v, str) and v.strip() == iterate.ASK:
                    continue  # asked on every run, as in sources.toml
                try:
                    iterate.parse_values(v)
                except iterate.IterateError as exc:
                    errors.append(f"{rwhere}.params.{k}: {exc}")
            for n, row in enumerate(r.get("each") or []):
                if not isinstance(row, dict) or any(
                    isinstance(v, (dict, list)) for v in row.values()
                ):
                    errors.append(f"{rwhere}.each[{n}]: should be a table of plain values")
    return errors


# ---- the verifier ----------------------------------------------------------------------


def verify(data: bytes) -> list[str]:
    """Every problem in the pack, with its place; empty when the pack is valid."""
    parsed, errors = _bytes(data)
    if errors or parsed is None:
        return errors
    errors = _schema(parsed)
    if errors:
        return errors
    return _rules(parsed)


def load(data: bytes) -> dict[str, Any]:
    """The parsed pack. Call only after verify() returned no errors."""
    parsed, errors = _bytes(data)
    if errors or parsed is None:
        raise ValueError("load() on a pack that doesn't verify")
    return parsed


def license_status(pack: dict[str, Any]) -> str:
    """What the preview says about reuse. Informational: it never blocks an import."""
    text = (pack.get("license") or "").strip()
    if pack.get("has_license") is True:
        if text:
            return f"License: {text.splitlines()[0][:80]}"
        return "Says it has a license, but none is in the file"
    if text:
        return f"License: {text.splitlines()[0][:80]} (has_license isn't set to true)"
    return "No license stated: the author hasn't said how it may be reused"


# ---- JSON Schema (docs/pack-schema.json is generated from this) ---------------------


def _json_type(t: type | tuple[type, ...]) -> dict[str, Any]:
    names = {str: "string", int: "integer", bool: "boolean", dict: "object", list: "array"}
    if isinstance(t, tuple):
        return {"type": [names[x] for x in t]}
    return {"type": names[t]}


def schema() -> dict[str, Any]:
    """The pack's shape for other tools. The verifier's rules (safe names, links, levels)
    go further than a schema can say: `injester verify` is the reference."""
    route = {
        "type": "object",
        "additionalProperties": False,
        "properties": {k: _json_type(t) for k, t in ROUTE_TYPES.items()},
    }
    source = {
        "type": "object",
        "additionalProperties": False,
        "required": ["routes"],
        "properties": {
            **{k: _json_type(t) for k, t in SOURCE_TYPES.items()},
            "routes": {"type": "object", "minProperties": 1, "additionalProperties": route},
        },
    }
    header = {k: _json_type(t) for k, t in HEADER_TYPES.items() if k != "sources"}
    header["format"] = {"type": "integer", "enum": list(FORMATS)}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "inJester source pack (*.injester.toml)",
        "type": "object",
        "additionalProperties": False,
        "required": ["format", "sources"],
        "properties": {
            **header,
            "sources": {"type": "object", "minProperties": 1, "additionalProperties": source},
        },
    }
