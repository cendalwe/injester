"""Generic REST client: request a route, follow pagination, return rows."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from injester.catalog.models import Route, Source
from injester.net import Fetcher
from injester.sources.common import SourceError, apply_auth, fill_url

MAX_PAGES = 100


def dig(data: Any, path: str | None) -> Any:
    """Follow a dotted path like "1" or "values.NGDP_RPCH" (numbers index lists).
    A path the answer doesn't have gives None: no rows (an answer with nothing in it, such
    as a range without dividends, often leaves the key out)."""
    if not path:
        return data
    for part in path.split("."):
        try:
            data = data[int(part)] if isinstance(data, list) else data[part]
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    return data


def iso_time(value: Any) -> Any:
    """A Unix time (seconds, or milliseconds when that large) as ISO 8601 UTC; anything else
    as it is."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    seconds = value / 1000 if abs(value) >= 1e11 else value
    try:
        when = datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return value
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def to_rows(data: Any, route: Route) -> list[dict[str, Any]]:
    rows = _shape(data, route)
    if route.unix_time:
        for row in rows:
            for col in route.unix_time:
                if col in row:
                    row[col] = iso_time(row[col])
    return rows


def _shape(data: Any, route: Route) -> list[dict[str, Any]]:
    data = dig(data, route.records)
    if route.transform == "nested_series":
        # {"USA": {"1980": 2.5, ...}, ...} -> [{"country": "USA", "year": "1980", "value": 2.5}]
        k1, k2 = (route.transform_keys + ["key", "subkey"])[:2]
        return [
            {k1: a, k2: b, "value": v}
            for a, inner in (data or {}).items()
            for b, v in (inner or {}).items()
        ]
    if route.transform == "columns":
        # {"time": [...], "temp": [...]} -> one row per index. transform_keys: more paths
        # (inside records) whose lists join them, e.g. "indicators.quote.0"
        if not isinstance(data, dict):
            return []
        cols = {k: v for k, v in data.items() if isinstance(v, list)}
        for path in route.transform_keys:
            more = dig(data, path)
            if isinstance(more, dict):
                cols.update({k: v for k, v in more.items() if isinstance(v, list)})
        n = max((len(v) for v in cols.values()), default=0)
        return [{k: (v[i] if i < len(v) else None) for k, v in cols.items()} for i in range(n)]
    if route.transform == "lists":
        # [[1700000000000, 42.1], ...] -> [{"time": 1700000000000, "price": 42.1}]
        names = route.transform_keys
        return [
            {(names[i] if i < len(names) else f"col{i + 1}"): v for i, v in enumerate(row)}
            for row in (data or [])
            if isinstance(row, list)
        ]
    if route.transform == "values":
        # {"1700000000": {"amount": 0.24}, ...} -> the inner records, keys dropped
        if not isinstance(data, dict):
            return []
        return [v for v in data.values() if isinstance(v, dict)]
    if data is None:
        return []
    if isinstance(data, dict):
        return [data]
    return [r if isinstance(r, dict) else {"value": r} for r in data]


def _get(
    net: Fetcher, url: str, params: dict[str, Any], headers=None, auth=None, key_env=None
) -> Any:
    resp = net.get(url, params=params, headers=headers, auth=auth)
    if resp.status in (401, 403) and key_env:
        raise SourceError(
            f"The API refused the key in {key_env} ({resp.status}). Check the key in your "
            ".env file, and the auth settings of this source in sources.toml."
        )
    net.check(resp)
    try:
        return resp.json()
    except ValueError as exc:
        ctype = resp.headers.get("content-type", "")
        if resp.content[:4] == b"PK\x03\x04" or "zip" in ctype:
            what = "a zip file"
        elif "csv" in ctype or "octet-stream" in ctype:
            what = "a file download"
        else:
            raise SourceError(f"{url} didn't answer with JSON") from exc
        raise SourceError(
            f'{url} answered with {what}, not JSON: set type = "file" for this source '
            "in sources.toml"
        ) from exc


def fetch(
    source: Source,
    route: Route,
    overrides: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
    level: int | None = None,
    notes: list[str] | None = None,
) -> list[dict[str, Any]]:
    if route.transform == "public_apis":
        from injester.sources import publicapis

        values = {**route.params, **(overrides or {})}
        return publicapis.fetch(source.url_template(route), values, client=client, level=level)
    url, params = fill_url(source.url_template(route), {**route.params, **(overrides or {})})
    headers: dict[str, str] = {}
    spec = source.auth_spec(route)
    auth = apply_auth(spec, headers, params)
    key_env = spec.get("key_env") if spec else None
    pag = route.paginate or {}
    limit = int(pag.get("max_pages", MAX_PAGES))
    with Fetcher(level, client=client) as net:
        if pag.get("type") == "until_empty":
            # Page numbers until a page comes back empty (or shorter than a full one).
            param = pag.get("param", "page")
            first = int(params.get(param) or _url_param(url, param) or pag.get("start", 1))
            rows: list[dict[str, Any]] = []
            size = 0
            for n in range(limit):
                page = to_rows(
                    _get(net, url, {**params, param: first + n}, headers, auth, key_env), route
                )
                rows += page
                size = size or len(page)
                if not page or len(page) < size:
                    break
            else:
                if notes is not None:
                    notes.append(
                        f"Stopped after {limit} pages ({len(rows):,} rows); there may be more. "
                        f"Raise the limit with max_pages in this route's paginate, or continue "
                        f"with -p {param}={first + limit}"
                    )
            return rows
        data = _get(net, url, params, headers, auth, key_env)
        rows = to_rows(data, route)
        if pag.get("type") == "page":
            pages = int(dig(data, pag["pages"]) or 1)
            for page in range(2, min(pages, limit) + 1):
                page_params = {**params, pag["param"]: page}
                rows += to_rows(_get(net, url, page_params, headers, auth, key_env), route)
        return rows


def _url_param(url: str, name: str) -> str | None:
    from urllib.parse import parse_qs, urlsplit

    return (parse_qs(urlsplit(url).query).get(name) or [None])[0]
