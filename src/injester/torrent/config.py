"""The torrent add-on's settings in config.toml.

[addons]
torrent = "accepted 2026-12-17 (notice 1)"   # written by `injester setup torrent`

[torrent]
client = "auto"                    # auto, qbittorrent or ktorrent
url = "http://localhost:8080"      # qBittorrent's Web UI (this machine only)
"""

from __future__ import annotations

import json
from datetime import date

from injester import settings
from injester.torrent.clients import CHOICES, DEFAULT_URL

NOTICE_VERSION = 1


def accepted() -> bool:
    value = settings.section("addons").get("torrent")
    return isinstance(value, str) and f"(notice {NOTICE_VERSION})" in value


def accept() -> None:
    stamp = f"accepted {date.today().isoformat()} (notice {NOTICE_VERSION})"
    settings.set_option("addons", "torrent", json.dumps(stamp))


def client() -> str:
    value = settings.section("torrent").get("client", "auto")
    return value if value in CHOICES else "auto"


def url() -> str:
    value = settings.section("torrent").get("url", DEFAULT_URL)
    return value if isinstance(value, str) and value.strip() else DEFAULT_URL
