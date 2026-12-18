"""gsheets sources: public Google Sheets, one CSV per tab, with no API key.

Accepted forms of `url`:
  https://docs.google.com/spreadsheets/d/<ID>/edit#gid=<GID>     (shared "anyone with the link")
  https://docs.google.com/spreadsheets/d/e/<PUB-ID>/pubhtml      (File > Share > Publish to web)
  <ID>                                                           (the long id alone)

Tabs are listed from the sheet's HTML view (their names and gids), and each tab is
downloaded through Google's own CSV export, so values come out as the sheet shows them.

Private sheets: every request takes its headers from sheets_auth(). Today it returns
none, and a route with auth = { type = "google", ... } is refused with a note that
support is on the way. Adding a token later changes only that function.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from injester.catalog.models import Route, Source, safe_part
from injester.sources.common import SourceError
from injester.sources.files import Confirm, as_fetcher, finish, stream_download

BASE = "https://docs.google.com/spreadsheets/d"
PRIVATE = (
    'This sheet is private, or not shared with "anyone with the link". Private sheets '
    "aren't supported yet; support is on the way."
)
_DOC = re.compile(r"docs\.google\.com/spreadsheets/(?:u/\d+/)?d/(e/)?([A-Za-z0-9_-]{20,})")
_GID = re.compile(r"[#?&]gid=(\d+)")
_BARE = re.compile(r"^[A-Za-z0-9_-]{25,}$")
_ITEM = re.compile(r'items\.push\(\{name: "((?:[^"\\]|\\.)*)".*?gid: "(\d+)"', re.S)
_TAB = re.compile(r'id="sheet-button-(\d+)"[^>]*>(?:\s*<[^>]+>)*\s*([^<]+?)\s*<')
_TITLE = re.compile(r"<title>(.*?)</title>", re.S | re.I)


@dataclass(frozen=True)
class Sheet:
    id: str
    published: bool = False  # a "publish to web" id (d/e/...)
    gid: str | None = None  # the tab named in the link

    def view_url(self) -> str:
        if self.published:
            return f"{BASE}/e/{self.id}/pubhtml"
        return f"{BASE}/{self.id}/htmlview"

    def csv_url(self, gid: str) -> str:
        if self.published:
            return f"{BASE}/e/{self.id}/pub?output=csv&single=true&gid={gid}"
        return f"{BASE}/{self.id}/export?format=csv&gid={gid}"


@dataclass(frozen=True)
class Tab:
    gid: str
    name: str


def parse(text: str) -> Sheet:
    t = text.strip()
    m = _DOC.search(t)
    if m:
        gid = _GID.search(t)
        return Sheet(m.group(2), bool(m.group(1)), gid.group(1) if gid else None)
    if _BARE.match(t):
        return Sheet(t)
    raise SourceError(
        "That isn't a Google Sheets link. Copy it from the address bar "
        "(docs.google.com/spreadsheets/d/…) or from Share > Publish to web."
    )


def is_sheet(text: str) -> bool:
    return bool(_DOC.search(text.strip()))


def sheets_auth(source: Source | None, route: Route | None) -> dict[str, str]:
    """Headers for a request to Google. The one place a token will be added."""
    spec = source.auth_spec(route) if source is not None and route is not None else None
    if spec and spec.get("type") == "google":
        raise SourceError(PRIVATE)
    return {}


def _private(resp_url: str, status: int) -> bool:
    return status in (401, 403) or "accounts.google.com" in resp_url or "ServiceLogin" in resp_url


def _js(text: str) -> str:
    """A JavaScript string literal's content as text (\\xNN, \\uNNNN, \\/ and friends)."""
    import json

    fixed = re.sub(r"\\x([0-9a-fA-F]{2})", r"\\u00\1", text).replace("\\/", "/")
    try:
        return json.loads(f'"{fixed}"')
    except ValueError:
        return text


def tabs(sheet: Sheet, client: Any, headers: dict[str, str] | None = None) -> tuple[str, list[Tab]]:
    """(the sheet's title, its tabs). One request to the sheet's HTML view."""
    net = as_fetcher(client)
    resp = net.get(sheet.view_url(), headers=headers or {})
    if _private(resp.url, resp.status):
        raise SourceError(PRIVATE)
    if resp.status == 404:
        raise SourceError(f"No such sheet: {sheet.id}", status=404)
    net.check(resp, resp.content)
    text = resp.content.decode(resp.encoding or "utf-8", "replace")
    title = ""
    m = _TITLE.search(text)
    if m:
        title = html.unescape(m.group(1)).strip()
        title = re.sub(r"\s*-\s*Google (Sheets|Drive|Planilhas|Hojas de cálculo)\s*$", "", title)
    found: list[Tab] = []
    pairs = [(gid, _js(name)) for name, gid in _ITEM.findall(text)] or _TAB.findall(text)
    for gid, name in pairs:
        if gid not in {t.gid for t in found}:
            found.append(Tab(gid, html.unescape(name).strip()))
    if not found:  # a one-tab sheet has no tab buttons
        found = [Tab(sheet.gid or "0", title or "sheet")]
    return title or sheet.id[:12], found


def pick(found: list[Tab], wanted: str | None, link_gid: str | None) -> list[Tab]:
    """The tabs a run takes: --tab (a name, a gid, or all), else the link's gid, else all."""
    if wanted and wanted.strip().lower() not in ("all", "*"):
        names = [w.strip() for w in wanted.split(",") if w.strip()]
        out = []
        for w in names:
            hit = next((t for t in found if t.gid == w or t.name.lower() == w.lower()), None)
            if hit is None:
                listing = ", ".join(f"{t.name} (gid {t.gid})" for t in found)
                raise SourceError(f"No tab {w!r} in this sheet. Tabs: {listing}")
            out.append(hit)
        return out
    if not wanted and link_gid is not None:
        hit = next((t for t in found if t.gid == link_gid), None)
        return [hit or Tab(link_gid, f"gid-{link_gid}")]
    return found


def fetch_gsheets(
    source: Source,
    route: Route,
    dest_dir: Path,
    params: dict[str, Any],
    confirm: Confirm | None,
    notes: list[str],
    client: httpx.Client | None = None,
    level: int | None = None,
) -> list[Path]:
    sheet = parse(route.url or source.base_url)
    headers = sheets_auth(source, route)
    wanted = params.get("tab") or route.tab
    saved: list[Path] = []
    with as_fetcher(client, level) as net:
        try:
            title, found = tabs(sheet, net, headers)
            chosen = pick(found, wanted, sheet.gid)
            notes.append(f"Google Sheet “{title}”: {len(chosen)} of {len(found)} tab(s)")
            for tab in chosen:
                path = stream_download(
                    net,
                    sheet.csv_url(tab.gid),
                    dest_dir,
                    headers=headers,
                    confirm=confirm,
                    fallback_name=f"{safe_part(tab.name, 'tab')}.csv",
                    label=f"{title} · {tab.name}",
                )
                if path.read_bytes()[:200].lstrip().lower().startswith((b"<!doctype", b"<html")):
                    path.unlink(missing_ok=True)
                    raise SourceError(PRIVATE)  # Google answered with a sign-in page
                final = path.with_name(f"{safe_part(tab.name, 'tab')}.csv")
                if final in saved:  # two tab names that make one file name ("a/b", "a b")
                    final = path.with_name(f"{safe_part(tab.name, 'tab')}-gid{tab.gid}.csv")
                if final != path:
                    path.replace(final)
                saved.append(final)
        except httpx.HTTPError as exc:
            raise SourceError(f"Google Sheets download failed: {exc}") from exc
    return finish(saved, route, notes)
