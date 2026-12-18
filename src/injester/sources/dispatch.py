"""Run any source: rows-based types return rows, file-based types return files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from injester.catalog.models import FILE_TYPES, Item
from injester.sources import api, browser, files, gsheets, huggingface, kaggle, tables
from injester.sources.common import SourceError


def fetch_rows(
    item: Item, params: dict[str, Any], level: int | None = None, notes: list[str] | None = None
) -> list[dict[str, Any]]:
    kind = item.kind
    if kind == "api":
        return api.fetch(item.source, item.route, params, level=level, notes=notes)
    if kind == "table":
        return tables.fetch_table(item.source, item.route, params, level=level)
    if kind == "browser":
        return browser.fetch_browser(item.source, item.route, params, level=level)
    if kind == "openbb":
        from injester import openbb_addon

        return openbb_addon.fetch(item.route.command or "", params, notes)
    raise SourceError(f"{kind} sources save files, not rows")


def fetch_files(
    item: Item,
    params: dict[str, Any],
    dest_dir: Path,
    confirm: files.Confirm | None,
    notes: list[str],
    level: int | None = None,
) -> list[Path]:
    src, route = item.source, item.route
    if item.kind == "file":
        return files.fetch_file(src, route, dest_dir, params, confirm, notes, level=level)
    if item.kind == "torrent":
        import injester.torrent as torrent
        from injester.sources.common import fill_url

        torrent.require()
        link, _ = fill_url(src.url_template(route), params, web=False)
        _, sent = torrent.send(link, dest_dir, item.path)
        where = f" → {sent.folder}" if sent.folder else ""
        notes.append(f"Sent to {sent.client}{where}")
        if sent.note:
            notes.append(sent.note)
        notes.append(torrent.IP_NOTE)
        return []
    if item.kind == "kaggle":
        return kaggle.fetch_kaggle(src, route, dest_dir, params, confirm, notes, level=level)
    if item.kind == "huggingface":
        return huggingface.fetch_huggingface(
            src, route, dest_dir, params, confirm, notes, level=level
        )
    if item.kind == "gsheets":
        return gsheets.fetch_gsheets(src, route, dest_dir, params, confirm, notes, level=level)
    raise SourceError(f"{item.kind} sources return rows, not files")


def is_file_type(item: Item) -> bool:
    return item.kind in FILE_TYPES
