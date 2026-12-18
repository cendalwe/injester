"""table and browser sources: turn HTML tables into rows.

Handles what real pages (Wikipedia especially) throw at you: rowspan and
colspan, two-row headers, footnote markers, hidden sort keys and layout tables.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import httpx
import lxml.html
from lxml import etree

from injester.catalog.models import Route, Source
from injester.net import Fetcher
from injester.sources.common import SourceError, apply_auth, fill_url

SKIP_CLASSES = ("navbox", "infobox", "metadata", "sidebar", "ambox", "mbox", "vertical-navbox")
FOOTNOTE = re.compile(r"\[\s*(?:\d+|[a-z]{1,2}|note\s*\d+|n\s*\d+|citation needed)\s*\]", re.I)
SPACES = re.compile(r"\s+")


@dataclass
class Table:
    index: int
    caption: str
    columns: list[str]
    rows: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> str:
        cols = ", ".join(self.columns[:5]) + ("…" if len(self.columns) > 5 else "")
        return f"{len(self.rows)} rows · {cols}"


def _clean(tree: Any) -> None:
    for bad in tree.xpath(
        "//sup[contains(concat(' ', normalize-space(@class), ' '), ' reference ')]"
        " | //span[contains(@style, 'display:none')] | //*[contains(@class, 'sortkey')]"
        " | //style | //script | //*[contains(@style, 'display: none')]"
    ):
        bad.drop_tree()
    for br in tree.iter("br"):
        br.tail = " " + (br.tail or "")


def _text(cell: Any) -> str:
    text = SPACES.sub(" ", cell.text_content()).strip()
    return FOOTNOTE.sub("", text).strip()


def _span(cell: Any, attr: str) -> int:
    try:
        return max(1, min(int(re.sub(r"\D", "", cell.get(attr, "1")) or 1), 500))
    except ValueError:
        return 1


def _own_rows(table: Any) -> list[Any]:
    """<tr>s of this table (directly or in thead/tbody/tfoot), not of nested tables."""
    rows = []
    for tr in table.iter("tr"):
        parent = tr.getparent()
        if parent is table or parent.getparent() is table:
            rows.append(tr)
    return rows


def _take_pending(pending: dict[int, tuple[int, str]], col: int, out: list[str]) -> int:
    """Copy cells that a rowspan above carries into this row. Returns the next column."""
    while col in pending:
        left, text = pending[col]
        out.append(text)
        if left <= 1:
            del pending[col]
        else:
            pending[col] = (left - 1, text)
        col += 1
    return col


def _grid(table: Any) -> list[tuple[bool, list[str]]]:
    """Expand rowspan/colspan into a full grid. Each row: (is_header, cells)."""
    pending: dict[int, tuple[int, str]] = {}  # column -> (rows left, text)
    grid: list[tuple[bool, list[str]]] = []
    for tr in _own_rows(table):
        cells = [c for c in tr if isinstance(c.tag, str) and c.tag in ("td", "th")]
        is_header = bool(cells) and (
            all(c.tag == "th" for c in cells) or tr.getparent().tag == "thead"
        )
        out: list[str] = []
        col = 0
        for cell in cells:
            col = _take_pending(pending, col, out)
            text = _text(cell)
            rs, cs = _span(cell, "rowspan"), _span(cell, "colspan")
            for _ in range(cs):
                out.append(text)
                if rs > 1:
                    pending[col] = (rs - 1, text)
                col += 1
        _take_pending(pending, col, out)
        if out:
            grid.append((is_header, out))
    return grid


def _columns(header_rows: list[list[str]], width: int) -> list[str]:
    names = []
    for i in range(width):
        parts: list[str] = []
        for row in header_rows:
            if i < len(row) and row[i] and row[i] not in parts:
                parts.append(row[i])
        names.append(" / ".join(parts) or f"column_{i + 1}")
    seen: dict[str, int] = {}
    unique = []
    for n in names:
        seen[n] = seen.get(n, 0) + 1
        unique.append(n if seen[n] == 1 else f"{n}_{seen[n]}")
    return unique


def _caption(table: Any) -> str:
    cap = table.find("caption")
    if cap is not None and _text(cap):
        return _text(cap)
    for prev in table.itersiblings(preceding=True):
        if isinstance(prev.tag, str) and re.fullmatch(r"h[1-4]|div", prev.tag):
            heading = prev
            if prev.tag == "div":
                heading = prev.find(".//h2")
                if heading is None:
                    heading = prev.find(".//h3")
            if heading is not None and _text(heading):
                return _text(heading)
    return ""


def parse_tables(html: str) -> list[Table]:
    try:
        tree = lxml.html.fromstring(html)
    except (etree.ParserError, ValueError) as exc:
        raise SourceError(f"Couldn't read the page's HTML: {exc}") from exc
    _clean(tree)
    tables: list[Table] = []
    for table in tree.iter("table"):
        if any(c in (table.get("class") or "") for c in SKIP_CLASSES):
            continue
        if next(table.iterancestors("table"), None) is not None:
            continue  # nested layout tables
        grid = _grid(table)
        width = max((len(cells) for _, cells in grid), default=0)
        if len(grid) < 3 or width < 2:
            continue  # a header plus at least 2 rows, and 2 columns: otherwise layout
        header_rows = []
        for is_header, cells in grid:
            if not is_header:
                break
            header_rows.append(cells)
        body = grid[len(header_rows) :]
        if not header_rows:  # no <th> row: use the first row as the header
            header_rows, body = [grid[0][1]], grid[1:]
        columns = _columns(header_rows, width)
        rows = []
        for _, cells in body:
            cells = cells + [""] * (width - len(cells))
            if not any(cells) or cells[: len(header_rows[0])] == header_rows[0]:
                continue  # empty or a repeated header
            rows.append(dict(zip(columns, cells[:width], strict=True)))
        if len(rows) >= 2:
            tables.append(Table(len(tables), _caption(table), columns, rows))
    return tables


def choose(tables: list[Table], route: Route) -> Table:
    if not tables:
        raise SourceError("No data tables found on the page.")
    if route.match:
        needle = route.match.casefold()
        for t in tables:
            haystack = " ".join([t.caption, *t.columns]).casefold()
            if needle in haystack:
                return t
        raise SourceError(f"No table mentions {route.match!r}. {_listing(tables)}")
    index = route.table or 0
    if index >= len(tables):
        raise SourceError(f"The page has {len(tables)} table(s); table = {index} is too high.")
    return tables[index]


def _listing(tables: list[Table]) -> str:
    return "Tables: " + "; ".join(f"{t.index}: {t.caption or t.summary()}" for t in tables[:8])


def fetch_html(url: str, query: dict[str, Any], headers: dict[str, str], auth, net: Fetcher) -> str:
    resp = net.get(url, params=query or None, headers=headers, auth=auth)
    net.check(resp)
    return resp.text


def fetch_table(
    source: Source,
    route: Route,
    params: dict[str, Any],
    client: httpx.Client | None = None,
    level: int | None = None,
) -> list[dict[str, Any]]:
    url, query = fill_url(source.url_template(route), params)
    headers: dict[str, str] = {}
    auth = apply_auth(source.auth_spec(route), headers, query)
    with Fetcher(2 if client is not None else level, client=client) as net:
        html = fetch_html(url, query, headers, auth, net)
    return choose(parse_tables(html), route).rows
