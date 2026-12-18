"""Catalog data model: a source holds routes (one dataset each).

A source's `type` says how its routes are fetched:
  api      JSON over HTTP                     -> rows
  file     download a file or zip             -> files
  kaggle   a Kaggle dataset                   -> files
  huggingface  a Hugging Face Hub dataset    -> files
  table    tables in a web page's HTML        -> rows
  browser  tables in a page rendered by a browser (optional add-on) -> rows
  torrent  a magnet or .torrent link handed to your own torrent client (add-on)
  gsheets  a public Google Sheet, one CSV per tab
  openbb   a command of OpenBB, run by OpenBB itself (optional add-on) -> rows
"""

from __future__ import annotations

import re
import string
from dataclasses import dataclass, field
from typing import Any

TYPES = (
    "api",
    "file",
    "kaggle",
    "huggingface",
    "table",
    "browser",
    "torrent",
    "gsheets",
    "openbb",
)
ROW_TYPES = ("api", "table", "browser", "openbb")
FILE_TYPES = ("file", "kaggle", "huggingface", "torrent", "gsheets")


def safe_part(text: str, fallback: str = "data") -> str:
    """One folder or file name made from a name in sources.toml or the catalog:
    no separators, no "..", nothing hidden, so output always stays inside out/."""
    s = re.sub(r"[^\w.-]+", "-", text).strip(".-_ ")
    return s[:100] or fallback


def placeholders(template: str | None) -> list[str]:
    """Names of {placeholders} in a URL template, in order, without duplicates."""
    if not template:
        return []
    names: list[str] = []
    for _, name, _, _ in string.Formatter().parse(template):
        if name is not None and name not in names:
            names.append(name)
    return names


@dataclass(frozen=True)
class Route:
    name: str
    title: str = ""
    description: str = ""
    path: str = ""
    url: str | None = None  # full URL; may hold {placeholders}
    type: str | None = None  # overrides the source's type
    params: dict[str, Any] = field(default_factory=dict)
    records: str | None = None  # dotted path to the rows, e.g. "1" or "values.NGDP_RPCH"
    paginate: dict[str, Any] | None = None
    transform: str | None = None  # None | "nested_series" | "columns" | "lists" | "values"
    # names (nested_series, lists) or, for columns, more paths whose lists join the columns
    transform_keys: list[str] = field(default_factory=list)
    unix_time: list[str] = field(default_factory=list)  # columns of Unix times -> ISO 8601 UTC
    tags: list[str] = field(default_factory=list)
    group: str = ""  # optional hierarchy layer inside a source
    # file / kaggle
    dataset: str | None = None  # kaggle "owner/slug", huggingface "owner/name"
    file: str | None = None  # keep only this file from a zip / kaggle dataset
    encoding: str | None = None  # of the source CSV; detected when unset
    delimiter: str | None = None  # of the source CSV; detected when unset
    convert: bool = True  # convert CSVs to the export settings
    # openbb
    command: str | None = None  # an OpenBB command, e.g. "oecd.gdp_nominal"; params: its options
    # gsheets
    tab: str | None = None  # a tab name or gid, several separated by commas, or "all"
    # table / browser
    table: int | None = None  # which table on the page (0 = first)
    match: str | None = None  # pick the first table whose caption/header contains this
    wait_for: str | None = None  # browser: CSS selector to wait for
    # auth (overrides the source's)
    auth: dict[str, Any] | None = None
    key_env: str | None = None
    fetch_level: int | None = None  # 1-5; overrides the source's and the user's setting
    each: list[dict[str, Any]] | None = None  # run once per table of values (see iterate.py)

    @property
    def label(self) -> str:
        return self.title or self.name


@dataclass(frozen=True)
class Source:
    code: str  # permanent unique code, e.g. "PA0001" (catalog) or "U0001" (yours)
    id: str  # slug, e.g. "worldbank"
    name: str
    base_url: str = ""
    type: str = "api"
    description: str = ""
    category: str = ""
    group: str = ""
    auth: Any = "none"  # "none", or a table like {type = "bearer", key_env = "X"}
    key_env: str | None = None
    paid: bool = False
    docs: str = ""
    fetch_level: int | None = None  # 1-5; set when the site needs more than the default
    local: bool = False  # True for sources from the user's sources.toml
    # Where an imported source came from: { kind, repo, path, ref, commit, id, hash }
    origin: dict[str, Any] | None = None
    routes: dict[str, Route] = field(default_factory=dict)

    @property
    def folder(self) -> str:
        return safe_part(f"{self.code}-{self.id}", "source")

    @property
    def path(self) -> str:
        """group/source, e.g. "USA/bls" (just the id when there's no group)."""
        return f"{self.group}/{self.id}" if self.group else self.id

    def route_type(self, route: Route) -> str:
        return route.type or self.type

    def url_template(self, route: Route) -> str:
        if route.url:
            return route.url
        return self.base_url.rstrip("/") + route.path

    def auth_spec(self, route: Route) -> dict[str, Any] | None:
        """{type, key_env, name} or None. Route settings win over the source's."""
        spec = route.auth if route.auth is not None else self.auth
        key_env = route.key_env or self.key_env
        if isinstance(spec, dict):
            spec = dict(spec)
            if key_env and not spec.get("key_env"):
                spec["key_env"] = key_env
            return spec if spec.get("type", "none") != "none" else None
        if key_env:
            return {"type": "bearer", "key_env": key_env}
        return None


@dataclass(frozen=True)
class Item:
    """One searchable, downloadable thing: a route of a source."""

    source: Source
    route: Route

    @property
    def ref(self) -> str:
        return f"{self.source.code} {self.route.name}"

    @property
    def path(self) -> str:
        """group/source/name, e.g. "USA/bls/qcew"."""
        return f"{self.source.path}/{self.route.name}"

    @property
    def kind(self) -> str:
        return self.source.route_type(self.route)
