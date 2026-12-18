"""Torrent add-on: hand magnet links to the torrent client on the user's machine.

inJester doesn't download anything here. It checks the link and passes it to the
user's own qBittorrent or KTorrent, which downloads under the user's own IP.
Off until `injester setup torrent` (where the user accepts the notice below).
"""

from __future__ import annotations

from pathlib import Path

from injester.sources.common import SourceError

NOTICE = """\
inJester only passes links to the torrent client already installed on this
computer (qBittorrent or KTorrent). It doesn't download, hide or protect anything:
your client downloads under your own IP address, as if you'd added the link yourself.

This add-on is for open data (NASA, space agencies, academic datasets, …).
Using inJester to get content you aren't authorized to get goes against its
user guidelines. What you download, and from where, is your responsibility."""

GATE = "Torrents are an add-on, off by default: run  injester setup torrent  (or /setup torrent)"
IP_NOTE = "Downloaded by your torrent client under your own IP; inJester only passed the link."


def require() -> None:
    from injester.torrent import config

    if not config.accepted():
        raise SourceError(GATE)


def send(text: str, folder: Path, source: str = "") -> tuple[object, object]:
    """Check the add-on and the link, hand it over, record it. Returns (Link, Sent)."""
    from injester.torrent import clients, config, ledger, magnet

    require()
    try:
        link = magnet.parse(text)
    except magnet.LinkError as exc:
        raise SourceError(str(exc)) from exc
    try:
        client = clients.detect(config.client(), config.url())
        folder.mkdir(parents=True, exist_ok=True)
        with _waiting(client.name):
            sent = client.add(link, folder)
    except clients.ClientError as exc:
        raise SourceError(str(exc)) from exc
    if not sent.folder or sent.folder != str(folder):
        _remove_if_empty(folder)
        if folder.parent.name == "torrents":
            _remove_if_empty(folder.parent)
    ledger.record(
        hash=link.info_hash,
        name=link.label,
        link=link.text,
        client=sent.client,
        folder=sent.folder,
        source=source,
    )
    return link, sent


def _waiting(name: str):
    from rich.console import Console

    return Console(stderr=True).status(f"Handing the link to {name}…")


def _remove_if_empty(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:
        pass
