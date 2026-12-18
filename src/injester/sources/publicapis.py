"""public-apis (github.com/public-apis/public-apis): the community list of free APIs.

The list lives in the repository's README, one Markdown table per category:

    ### Weather
    API | Description | Auth | HTTPS | CORS
    |:---|:---|:---|:---|:---|
    | [wttr.in](https://wttr.in/:help) | Weather in your terminal | No | Yes | Yes |

It is read live on every run (one ~200 KB request, no cache), so a new entry upstream shows
up at once. Each API becomes a row: name, category, description, auth, https, cors, url.
The list is MIT-licensed, (c) public-apis and its contributors.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from injester.net import Fetcher
from injester.sources.common import SourceError

README_URL = "https://raw.githubusercontent.com/public-apis/public-apis/master/README.md"
HOME = "https://github.com/public-apis/public-apis"
COLUMNS = ("name", "category", "description", "auth", "https", "cors", "url")

_CELL_SPLIT = re.compile(r"(?<!\\)\|")
_LINK = re.compile(r"^\[(?P<name>[^\]]+)\]\((?P<url>[^)\s]+)\)$")


def _cells(line: str) -> list[str]:
    parts = [p.strip().replace("\\|", "|") for p in _CELL_SPLIT.split(line.strip())]
    if parts and parts[0] == "":
        parts = parts[1:]
    if parts and parts[-1] == "":
        parts = parts[:-1]
    return parts


def _auth(text: str) -> str:
    value = text.strip().strip("`").strip()
    return "none" if value.lower() in ("", "no", "none") else value


def _yes_no(text: str) -> str:
    value = text.strip().strip("`").strip().lower()
    return value if value in ("yes", "no") else "unknown"


def parse(markdown: str) -> list[dict[str, str]]:
    """Every API in the README, in its order. Only the category tables count: the sponsor
    and MCP tables above "## Index" have other columns and are skipped."""
    rows: list[dict[str, str]] = []
    in_list = False
    category = ""
    for raw in markdown.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            heading = line[3:].strip().lower()
            if heading == "index":
                in_list = True
                category = ""
                continue
            if in_list and heading in ("license", "contributing"):
                break
        if not in_list:
            continue
        if line.startswith("### "):
            category = line[4:].strip()
            continue
        if not category or not line.startswith("|"):
            continue
        cells = _cells(line)
        if len(cells) != 5:
            continue
        link = _LINK.match(cells[0])
        if not link:  # the header and the |:---| line
            continue
        rows.append(
            {
                "name": link["name"].strip(),
                "category": category,
                "description": cells[1],
                "auth": _auth(cells[2]),
                "https": _yes_no(cells[3]),
                "cors": _yes_no(cells[4]),
                "url": link["url"],
            }
        )
    return rows


def categories(rows: list[dict[str, str]]) -> list[tuple[str, int]]:
    """(category, number of APIs), in the README's order."""
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["category"]] = counts.get(r["category"], 0) + 1
    return list(counts.items())


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[\s,]+", text.lower()) if w]


def _has(word: str, text: str) -> bool:
    """The word at the start of a word in text: "us" finds "US data", not "census"."""
    return re.search(r"(?<![a-z0-9])" + re.escape(word), text) is not None


def search(rows: list[dict[str, str]], query: str) -> list[dict[str, str]]:
    """APIs that have every word of the query (at the start of a word) in their name,
    category or description.
    Name matches come first, then category matches, then the README's order."""
    words = _words(query)
    if not words:
        return list(rows)
    hits: list[tuple[int, int, dict[str, str]]] = []
    for n, r in enumerate(rows):
        name, cat = r["name"].lower(), r["category"].lower()
        text = f"{name} {cat} {r['description'].lower()}"
        if all(_has(w, text) for w in words):
            rank = sum(2 for w in words if _has(w, name)) + sum(1 for w in words if _has(w, cat))
            hits.append((-rank, n, r))
    return [r for _, _, r in sorted(hits, key=lambda h: (h[0], h[1]))]


def select(
    rows: list[dict[str, str]],
    query: str | None = None,
    category: str | None = None,
    auth: str | None = None,
    https: str | None = None,
    cors: str | None = None,
) -> list[dict[str, str]]:
    """Filter the list. category matches a part of the name ("open" finds "Open Data");
    auth, https and cors match exactly ("none", "apiKey", "OAuth"; "yes", "no")."""
    out = rows
    if category:
        want = category.strip().lower()
        exact = [r for r in out if r["category"].lower() == want]
        out = exact or [r for r in out if want in r["category"].lower()]
    for key, value in (("auth", auth), ("https", https), ("cors", cors)):
        if value:
            out = [r for r in out if r[key].lower() == str(value).strip().lower()]
    if query:
        out = search(out, query)
    return out


def load(net: Fetcher, url: str = README_URL) -> list[dict[str, str]]:
    """Download the README and parse it."""
    resp = net.get(url)
    net.check(resp)
    rows = parse(resp.text)
    if not rows:
        raise SourceError(
            f"{url} didn't look like the public-apis list (no API tables found). "
            f"The list may have moved: see {HOME}"
        )
    return rows


FILTERS = ("query", "category", "auth", "https", "cors")


def fetch(
    url: str,
    params: dict[str, Any],
    client: httpx.Client | None = None,
    level: int | None = None,
) -> list[dict[str, Any]]:
    """Rows for a catalog route (transform = "public_apis"): the list, filtered by the
    route's params. Unknown params are refused, so a typo doesn't return everything."""
    unknown = sorted(k for k, v in params.items() if k not in FILTERS and v not in (None, ""))
    if unknown:
        raise SourceError(f"public-apis takes {', '.join(FILTERS)}; not {', '.join(unknown)}")
    # The catalog asks for a value with a placeholder in the fragment ("README.md#{query}"):
    # it names the value to ask for, and is never sent.
    with Fetcher(level, client=client) as net:
        rows = load(net, url.split("#", 1)[0])
    picked = select(rows, **{k: (str(params[k]) if params.get(k) else None) for k in FILTERS})
    if not picked and params.get("category"):
        names = ", ".join(c for c, _ in categories(rows))
        raise SourceError(f"No category matches {params['category']!r}. Categories: {names}")
    return [dict(r) for r in picked]
