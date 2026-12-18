"""What inJester handed to a torrent client: <state>/torrents.json."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from injester import paths


def file() -> Path:
    return paths.state_dir() / "torrents.json"


def entries() -> list[dict[str, Any]]:
    try:
        data = json.loads(file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


def _write(items: list[dict[str, Any]]) -> None:
    f = file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def record(**entry: Any) -> None:
    entry.setdefault("sent", datetime.now().isoformat(timespec="seconds"))
    items = [e for e in entries() if not (e.get("hash") and e.get("hash") == entry.get("hash"))]
    _write([*items, entry])


def forget(hashes: set[str]) -> int:
    items = entries()
    keep = [e for e in items if e.get("hash") not in hashes]
    _write(keep)
    return len(items) - len(keep)
