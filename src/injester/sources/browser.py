"""browser sources: draw the page in a headless browser, then read its tables.

Levels 1-3 use Playwright's Chromium; levels 4-5 use Scrapling's StealthyFetcher
(see injester.net). Both come with the add-on:  injester setup browser
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from injester.catalog.models import Route, Source
from injester.net import SETUP_HINT, Fetcher, playwright_available, stealth_available
from injester.sources.common import fill_url
from injester.sources.tables import choose, parse_tables

__all__ = ["SETUP_HINT", "available", "fetch_browser"]


def available(level: int = 2) -> bool:
    return stealth_available() if level >= 4 else playwright_available()


def fetch_browser(
    source: Source, route: Route, params: dict[str, Any], level: int | None = None
) -> list[dict[str, Any]]:
    url, query = fill_url(source.url_template(route), params)
    if query:
        url += ("&" if "?" in url else "?") + urlencode(query)
    with Fetcher(level) as net:
        html = net.render(url, route.wait_for)
    return choose(parse_tables(html), route).rows
