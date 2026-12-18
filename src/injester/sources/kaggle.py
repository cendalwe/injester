"""kaggle sources: public datasets download without an account.

Set KAGGLE_USERNAME and KAGGLE_KEY in .env to reach datasets that need sign-in.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from injester import secrets
from injester.catalog.models import Route, Source
from injester.net import Fetcher
from injester.sources.common import SourceError
from injester.sources.files import LARGE_BYTES, Confirm, as_fetcher, finish, human, stream_download

API = "https://www.kaggle.com/api/v1"


def handle(dataset: str) -> str:
    """Accept owner/slug or a kaggle.com/datasets/owner/slug URL."""
    d = dataset.strip().rstrip("/")
    if "kaggle.com/datasets/" in d:
        d = d.split("kaggle.com/datasets/", 1)[1]
    parts = d.split("/")
    if len(parts) < 2 or not all(parts[:2]):
        raise SourceError(f"Kaggle dataset should look like owner/slug, got {dataset!r}")
    return f"{parts[0]}/{parts[1]}"


def _auth() -> tuple[str, str] | None:
    user, key = secrets.get("KAGGLE_USERNAME"), secrets.get("KAGGLE_KEY")
    return (user, key) if user and key else None


def list_files(dataset: str, client: Fetcher | httpx.Client) -> list[dict[str, Any]]:
    net = as_fetcher(client)
    resp = net.get(f"{API}/datasets/list/{handle(dataset)}", auth=_auth())
    if resp.status == 404:
        raise SourceError(f"Kaggle dataset {dataset!r} not found (or it needs sign-in)", status=404)
    net.check(resp)
    data = resp.json()
    if data.get("errorMessage"):
        raise SourceError(f"Kaggle: {data['errorMessage']}")
    return [
        {"name": f.get("name"), "bytes": int(f.get("totalBytes") or 0)}
        for f in data.get("datasetFiles", [])
    ]


def fetch_kaggle(
    source: Source,
    route: Route,
    dest_dir: Path,
    params: dict[str, Any],
    confirm: Confirm | None,
    notes: list[str],
    client: httpx.Client | None = None,
    level: int | None = None,
) -> list[Path]:
    net = as_fetcher(client, level)
    try:
        ds = handle(route.dataset or "")
        files = list_files(ds, net)
        wanted = [f for f in files if not route.file or f["name"] == route.file]
        if route.file and not wanted:
            names = ", ".join(f["name"] for f in files)
            raise SourceError(f"{route.file!r} isn't in {ds}. Files: {names}")
        size = sum(f["bytes"] for f in wanted)
        notes.append(f"Kaggle {ds}: {len(wanted)} file(s), {human(size)} uncompressed")
        if size > LARGE_BYTES and confirm is not None and not confirm(size):
            raise SourceError("Cancelled: download not started.")
        saved = stream_download(
            net,
            f"{API}/datasets/download/{ds}",
            dest_dir,
            auth=_auth(),
            confirm=None,  # already asked, using the size Kaggle reports
            fallback_name=ds.split("/")[1] + ".zip",
            label=f"Kaggle · {ds}",
        )
    except httpx.HTTPError as exc:
        raise SourceError(f"Kaggle download failed: {exc}") from exc
    finally:
        net.close()
    return finish([saved], route, notes)


def looks_like_dataset(text: str) -> bool:
    """owner/slug or a kaggle.com/datasets link, as opposed to search words."""
    t = text.strip()
    if "kaggle.com/datasets/" in t:
        return True
    return " " not in t and t.count("/") == 1 and all(t.split("/"))


def search(words: str, client: Fetcher | httpx.Client, page: int = 1) -> list[dict[str, Any]]:
    """Kaggle's own dataset search (works without an account; keys are sent if set)."""
    net = as_fetcher(client)
    resp = net.get(f"{API}/datasets/list", params={"search": words, "page": page}, auth=_auth())
    net.check(resp)
    try:
        data = resp.json()
    except ValueError as exc:
        raise SourceError("Kaggle's search didn't answer with JSON") from exc
    if not isinstance(data, list):
        raise SourceError(f"Kaggle: {data.get('message') or data}")
    out = []
    for d in data:
        ref = d.get("ref") or ""
        if "/" not in ref:
            continue
        out.append(
            {
                "ref": ref,
                "title": d.get("title") or ref,
                "bytes": int(d.get("totalBytes") or 0),
                "downloads": int(d.get("downloadCount") or 0),
                "updated": str(d.get("lastUpdated") or "")[:10],
                "license": d.get("licenseName") or "",
            }
        )
    return out
