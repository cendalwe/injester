"""Your own sources, in sources.toml in the config folder. They stay on this machine:
inJester never uploads them. Reading never raises; mistakes come back as messages."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from injester import paths
from injester.catalog.models import TYPES, Route, Source
from injester.openbb_addon.runner import valid as valid_command
from injester.settings import parse_level

FILE_NAME = "sources.toml"
CODE_RE = re.compile(r"^U\d{4,}$")

TEMPLATE = """\
# inJester: your own sources
# ============================================================================
# This file lives only on this machine. inJester never uploads it.
# Add entries with  /add <url>  in the shell (or  injester add <url>), or by hand.
# Changes apply the next time you search or run /sources.
#
# You are entirely responsible for how you crawl the URLs you add here.
#
# YOUR HIERARCHY: group / source / dataset, e.g. USA / bls / qcew
#   group = "USA"                  on a source: your top level ("USA/CA" nests deeper)
#   [sources.bls]                  one source: a site, an API, a Kaggle author...
#   [sources.bls.routes.qcew]      one dataset inside it
#   Fastest way:  /add <url> --to USA/bls/qcew
#   Run it with  /get USA/bls/qcew  (or /get U0001 qcew); /get USA lists the group.
#   Edits here show up at your next command in the shell; no restart needed.
#
# TYPES (type = "...", on the source; a route can override it)
#   api      JSON from an HTTP API          -> csv/json rows
#   file     a file or .zip download        -> files (CSVs converted to your settings)
#   kaggle   a public Kaggle dataset        -> files (no Kaggle account needed)
#   huggingface  a Hugging Face Hub dataset -> files (HF_TOKEN in .env for gated ones)
#   table    tables in a web page (HTML)    -> csv/json rows
#   browser  tables in a page drawn by JavaScript; needs  injester setup browser
#
# PLACEHOLDERS
#   A {name} in a url is filled from params, from  -p name=value, or you're asked:
#   url = "https://example.org/data/{year}.zip"   params = { year = "2024" }
#   Params that aren't placeholders are sent as query parameters.
#
# RANGES & LISTS (run a dataset once per value; one output file per value)
#   params = { year = "?" }                 ask every run (a value, a range or a list)
#   params = { year = "2021..2026" }        a range; "2020..2026/2" steps; months "2024-01..2024-06"
#   params = { state = ["CA", "NY"] }       a list (also "[CA,NY]")
#   each = [{ state = "CA", fips = "06" }, { state = "NY", fips = "36" }]   exact pairs
#   Or on demand:  /get USA/bls/qcew year=2021..2024
#
# TORRENTS (add-on, off by default: injester setup torrent)
#   type = "torrent", url = "magnet:?xt=urn:btih:…"   handed to YOUR qBittorrent/KTorrent,
#   which downloads under your own IP. Open data only; what you download is on you.
#
# PAGES
#   paginate = { type = "until_empty", param = "page" }   page numbers until an empty page
#
# APIS THAT NEED A KEY (rare; /add asks when an API answers 401)
#   key_env = "MYAPI_KEY" + auth = { type = "header", name = "X-Api-Key" }
#   The key itself goes in .env, never here. Guide: docs/keys.md in the inJester repo
#
# FETCH LEVEL (how hard inJester tries; your setting is in config.toml)
#   fetch_level = 3                  1 polite, 2 standard (default), 3 browser-like,
#                                    4 stealth browser, 5 maximum (solves Cloudflare checks)
#   /add sets it when a site needs more than your setting, after asking you.
#
# CODES
#   code = "U0001" is permanent and names the output folder (out/U0001-<id>/).
#   Leave it out on a new source and inJester adds the next free one.
# ============================================================================


# ---- Examples (remove the leading "# " to use them) -------------------------

# [sources.bls]
# type = "file"
# name = "U.S. Bureau of Labor Statistics"
# group = "USA"
#
# [sources.bls.routes.qcew]
# url = "https://data.bls.gov/cew/data/api/{year}/a/area/US000.csv"
# params = { year = "2023" }

# [sources.kaggle-economics]
# type = "kaggle"
# name = "Kaggle: economics"
#
# [sources.kaggle-economics.routes.inflation]
# dataset = "razvanmihaihanghicel/inflation-rates-by-country-and-region-19742019"

# [sources.hf-iris]
# type = "huggingface"
# name = "Hugging Face: iris"
#
# [sources.hf-iris.routes.iris]
# dataset = "scikit-learn/iris"
# file = "Iris.csv"

# [sources.wikipedia]
# type = "table"
# name = "Wikipedia"
#
# [sources.wikipedia.routes.gdp-nominal]
# url = "https://en.wikipedia.org/wiki/List_of_countries_by_GDP_(nominal)"
# match = "IMF"            # or: table = 0  (the first table on the page)

# [sources.treasury]
# type = "api"
# name = "U.S. Treasury Fiscal Data"
# group = "USA"
#
# [sources.treasury.routes.debt-to-penny]
# url = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/debt_to_penny"
# records = "data"

# ---- Your sources ------------------------------------------------------------
"""


def path() -> Path:
    return paths.config_dir() / FILE_NAME


@dataclass
class Loaded:
    sources: list[Source] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


_ROUTE_FIELDS = {f.name for f in fields(Route)} - {"name"}
_SOURCE_FIELDS = {f.name for f in fields(Source)} - {"routes", "local", "id"}


def _read(file: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        with file.open("rb") as f:
            return tomllib.load(f), None
    except OSError as exc:
        return None, f"{file} can't be read: {exc.strerror or exc}"
    except tomllib.TOMLDecodeError as exc:
        return None, f"{file} has a mistake: {exc}"


def _route(name: str, raw: Any, where: str, problems: list[str]) -> Route | None:
    if not isinstance(raw, dict):
        problems.append(f"{where}: should be a table")
        return None
    unknown = sorted(set(raw) - _ROUTE_FIELDS)
    if unknown:
        problems.append(f"{where}: unknown setting(s) {', '.join(unknown)} (ignored)")
    kwargs = {k: v for k, v in raw.items() if k in _ROUTE_FIELDS}
    if "table" in kwargs and not isinstance(kwargs["table"], int):
        problems.append(f"{where}: table must be a number (0 = first table)")
        return None
    if "fetch_level" in kwargs and parse_level(kwargs["fetch_level"]) is None:
        problems.append(f"{where}: fetch_level must be a whole number from 1 to 5")
        return None
    if "each" in kwargs and not (
        isinstance(kwargs["each"], list) and all(isinstance(e, dict) for e in kwargs["each"])
    ):
        problems.append(f'{where}: each must be a list of tables, like each = [{{ state = "CA" }}]')
        return None
    if "params" in kwargs and not isinstance(kwargs["params"], dict):
        problems.append(f'{where}: params must be a table, like params = {{ year = "2024" }}')
        return None
    try:
        return Route(name=name, **kwargs)
    except TypeError as exc:
        problems.append(f"{where}: {exc}")
        return None


def _check(source: Source, problems: list[str]) -> bool:
    where = f"[sources.{source.id}]"
    ok = True
    for r in source.routes.values():
        kind = source.route_type(r)
        rw = f"{where} route {r.name}"
        if kind not in TYPES:
            problems.append(f"{rw}: type must be one of {', '.join(TYPES)}")
            ok = False
        elif kind in ("kaggle", "huggingface") and not r.dataset:
            shape = "owner/slug" if kind == "kaggle" else "owner/name"
            problems.append(f'{rw}: needs dataset = "{shape}"')
            ok = False
        elif kind == "openbb" and not valid_command(r.command or ""):
            problems.append(f'{rw}: needs command = "<an OpenBB command>"')
            ok = False
        elif kind not in ("kaggle", "huggingface", "openbb") and not (
            r.url or (source.base_url and r.path)
        ):
            problems.append(f"{rw}: needs a url")
            ok = False
    return ok


def parse(data: dict[str, Any]) -> Loaded:
    out = Loaded()
    for key, value in data.items():
        if key != "sources":
            out.problems.append(
                f"{key} = {_toml_value(value)} is outside any source: move it to the lines "
                "right under its [sources.<id>] header"
            )
    raw_sources = data.get("sources", {})
    if not isinstance(raw_sources, dict):
        out.problems.append("sources must be tables like [sources.my-source]")
        return out
    for sid, raw in raw_sources.items():
        where = f"[sources.{sid}]"
        if not isinstance(raw, dict):
            out.problems.append(f"{where}: should be a table")
            continue
        routes: dict[str, Route] = {}
        for rname, rraw in (raw.get("routes") or {}).items():
            route = _route(rname, rraw, f"{where} route {rname}", out.problems)
            if route:
                routes[rname] = route
        if not routes:
            out.problems.append(f"{where}: has no routes; add [sources.{sid}.routes.<name>]")
            continue
        unknown = sorted(set(raw) - _SOURCE_FIELDS - {"routes"})
        if unknown:
            out.problems.append(f"{where}: unknown setting(s) {', '.join(unknown)} (ignored)")
        kwargs = {k: v for k, v in raw.items() if k in _SOURCE_FIELDS}
        if "fetch_level" in kwargs and parse_level(kwargs["fetch_level"]) is None:
            out.problems.append(f"{where}: fetch_level must be a whole number from 1 to 5")
            continue
        kwargs.setdefault("name", sid)
        kwargs.setdefault("code", "")
        try:
            source = Source(id=sid, local=True, routes=routes, **kwargs)
        except TypeError as exc:
            out.problems.append(f"{where}: {exc}")
            continue
        if source.type not in TYPES:
            out.problems.append(f"{where}: type must be one of {', '.join(TYPES)}")
            continue
        if "type" not in raw and not any(r.type for r in routes.values()):
            out.problems.append(
                f'{where}: has no type, so it\'s treated as "api" (JSON). '
                'For a zip or CSV download set type = "file"'
            )
        if _check(source, out.problems):
            out.sources.append(source)
    return out


def next_code(used: set[str]) -> str:
    n = 1
    while f"U{n:04d}" in used:
        n += 1
    return f"U{n:04d}"


def _adopt_stray_keys(text: str, pos: int) -> tuple[int, list[str]]:
    """Where to put a new [sources.x] header that goes before pos: above any
    `key = value` lines right before it that sit outside every table (a top-level
    key is never valid here, so they were meant for this source). Returns the
    position and the keys that will end up under the header."""
    head = text[:pos]
    if re.search(r"^\s*\[", head, re.M):  # some table is open above: leave it alone
        return pos, []
    lines = head.splitlines(keepends=True)
    i, adopted = len(lines), []
    while i > 0:
        line = lines[i - 1]
        if not line.strip():
            i -= 1
            continue
        m = re.match(r"\s*([A-Za-z0-9_-]+)\s*=", line)
        if not m or m.group(1) == "code":
            break
        adopted.append(m.group(1))
        i -= 1
    while i < len(lines) and not lines[i].strip():  # keep blank lines above the header
        i += 1
    if not adopted:
        return pos, []
    return sum(len(x) for x in lines[:i]), list(reversed(adopted))


def _ensure_codes(file: Path, data: dict[str, Any]) -> list[str]:
    """Give sources without a valid code the next free one, by inserting a
    `code = "U000N"` line under their header. Returns the assigned notes."""
    raw_sources = data.get("sources")
    if not isinstance(raw_sources, dict):
        return []
    used = {v.get("code") for v in raw_sources.values() if isinstance(v, dict) and v.get("code")}
    missing = [
        sid
        for sid, v in raw_sources.items()
        if isinstance(v, dict) and not CODE_RE.match(str(v.get("code", "")))
    ]
    if not missing:
        return []
    text = file.read_text(encoding="utf-8")
    notes = []
    for sid in missing:
        code = next_code(used)
        header = re.compile(
            rf'^(\s*\[\s*sources\s*\.\s*(?:"{re.escape(sid)}"|{re.escape(sid)})\s*\]\s*)$', re.M
        )
        match = header.search(text)
        if not match:
            # The source only exists through [sources.<id>.routes...]: give it a header.
            sub_header = re.compile(
                rf'^\s*\[\s*sources\s*\.\s*(?:"{re.escape(sid)}"|{re.escape(sid)})\s*\.', re.M
            )
            first = sub_header.search(text)
            if not first:
                continue
            at, adopted = _adopt_stray_keys(text, first.start())
            text = text[:at] + f'[sources.{_key(sid)}]\ncode = "{code}"\n' + text[at:]
            note = f"{sid}: added a [sources.{sid}] header with code {code}"
            if adopted:
                note += f" and moved {', '.join(adopted)} under it"
            notes.append(note)
            used.add(code)
            raw_sources[sid]["code"] = code
            continue
        existing = raw_sources[sid].get("code")
        if existing:  # an invalid code: replace it
            notes.append(f"{sid}: code {existing!r} isn't like U0001; changed to {code}")
            text = re.sub(
                rf'(\[\s*sources\s*\.\s*"?{re.escape(sid)}"?\s*\][^\[]*?)^\s*code\s*=.*$',
                lambda m, c=code: m.group(1) + f'code = "{c}"',
                text,
                count=1,
                flags=re.M | re.S,
            )
        else:
            text = text[: match.end()] + f'\ncode = "{code}"' + text[match.end() :]
            notes.append(f"{sid}: assigned code {code}")
        used.add(code)
        raw_sources[sid]["code"] = code
    before = file.read_text(encoding="utf-8")
    file.write_text(text, encoding="utf-8")
    if _read(file)[0] is None:  # never leave the file broken
        file.write_text(before, encoding="utf-8")
        return [f'couldn\'t add codes automatically; add code = "{next_code(used)}" by hand']
    return notes


def load() -> Loaded:
    file = path()
    if not file.is_file():
        return Loaded()
    data, problem = _read(file)
    if data is None:
        return Loaded(problems=[problem or f"{file} can't be read"])
    notes: list[str] = []
    try:
        notes = _ensure_codes(file, data)
    except OSError as exc:
        notes = [f"couldn't add codes to {file}: {exc.strerror or exc}"]
    if notes:
        data, problem = _read(file)
        if data is None:
            return Loaded(problems=[problem or "unreadable after adding codes"])
    loaded = parse(data)
    codes = [s.code for s in loaded.sources]
    dupes = sorted({c for c in codes if codes.count(c) > 1})
    if dupes:
        loaded.problems.append(f"duplicate code(s) {', '.join(dupes)}: give each source its own")
    loaded.problems = [f"{file.name}: {p}" for p in notes + loaded.problems]
    return loaded


# ---- writing -------------------------------------------------------------------


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        inner = ", ".join(f"{_key(k)} = {_toml_value(v)}" for k, v in value.items())
        return "{ " + inner + " }" if inner else "{}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"can't write {type(value).__name__} to TOML")


def _key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)


def render(sid: str, source: dict[str, Any], routes: dict[str, dict[str, Any]]) -> str:
    lines = ["", f"[sources.{_key(sid)}]"]
    lines += [f"{_key(k)} = {_toml_value(v)}" for k, v in source.items() if v not in (None, "")]
    for rname, r in routes.items():
        lines += ["", f"[sources.{_key(sid)}.routes.{_key(rname)}]"]
        lines += [f"{_key(k)} = {_toml_value(v)}" for k, v in r.items() if v not in (None, "")]
    return "\n".join(lines) + "\n"


def ensure_file() -> Path:
    file = path()
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(TEMPLATE, encoding="utf-8")
    return file


def existing_ids_and_codes() -> tuple[set[str], set[str]]:
    file = path()
    if not file.is_file():
        return set(), set()
    data, _ = _read(file)
    raw = (data or {}).get("sources") or {}
    ids = set(raw) if isinstance(raw, dict) else set()
    codes = {v.get("code") for v in raw.values() if isinstance(v, dict) and v.get("code")}
    return ids, codes


def append(
    sid: str,
    source: dict[str, Any],
    routes: dict[str, dict[str, Any]],
    code: str | None = None,
) -> str:
    """Append a new source, keeping everything already in the file. Returns its code
    (the given one, e.g. to keep a source's code when an update replaces it)."""
    ids, codes = existing_ids_and_codes()
    if sid in ids:
        raise ValueError(f"a source with id {sid!r} already exists")
    if code is not None and code in codes:
        raise ValueError(f"code {code} is already used")
    code = code or next_code(codes)
    file = ensure_file()
    block = render(sid, {"code": code, **source}, routes)
    text = file.read_text(encoding="utf-8")
    if not text.endswith("\n"):
        text += "\n"
    file.write_text(text + block, encoding="utf-8")
    # The result must still parse; undo otherwise.
    data, problem = _read(file)
    if data is None:
        file.write_text(text, encoding="utf-8")
        raise ValueError(problem or "the new entry didn't parse")
    return code


def add_route(sid: str, rname: str, route: dict[str, Any]) -> str:
    """Add a route to an existing source (TOML allows the table anywhere after it).
    Returns the source's code."""
    file = path()
    data, problem = _read(file)
    if data is None:
        raise ValueError(problem or f"{file} can't be read")
    raw = (data.get("sources") or {}).get(sid)
    if not isinstance(raw, dict):
        raise ValueError(f"no source with id {sid!r}")
    if rname in (raw.get("routes") or {}):
        raise ValueError(f"{sid} already has a route named {rname!r}")
    if route.get("type") == raw.get("type", "api"):
        route = {k: v for k, v in route.items() if k != "type"}  # same as the source
    lines = ["", f"[sources.{_key(sid)}.routes.{_key(rname)}]"]
    lines += [f"{_key(k)} = {_toml_value(v)}" for k, v in route.items() if v not in (None, "")]
    text = file.read_text(encoding="utf-8")
    if not text.endswith("\n"):
        text += "\n"
    file.write_text(text + "\n".join(lines) + "\n", encoding="utf-8")
    check, problem = _read(file)
    if check is None:
        file.write_text(text, encoding="utf-8")
        raise ValueError(problem or "the new route didn't parse")
    return str(raw.get("code", ""))


_HEADER = re.compile(r'^\s*\[\s*sources\s*\.\s*(?:"([^"]+)"|([A-Za-z0-9_-]+))\s*[.\]]')


def remove(sid: str) -> None:
    """Take a source out of the file: its [sources.<id>] table and every table under it.
    Everything else (comments, other sources) stays as it is. Undone if the result
    doesn't parse or still holds the source."""
    file = path()
    before = file.read_text(encoding="utf-8")
    out, skipping = [], False
    for line in before.splitlines(keepends=True):
        if line.lstrip().startswith("["):
            m = _HEADER.match(line)
            skipping = bool(m and (m.group(1) or m.group(2)) == sid)
        if not skipping:
            out.append(line)
    text = "".join(out)
    file.write_text(text, encoding="utf-8")
    data, problem = _read(file)
    if data is None or sid in (data.get("sources") or {}):
        file.write_text(before, encoding="utf-8")
        raise ValueError(problem or f"couldn't remove {sid!r} cleanly; edit sources.toml by hand")


def raw_sources() -> dict[str, dict[str, Any]]:
    """The sources as written in the file (an empty dict when there is none)."""
    file = path()
    if not file.is_file():
        return {}
    data, _ = _read(file)
    raw = (data or {}).get("sources") or {}
    return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}
