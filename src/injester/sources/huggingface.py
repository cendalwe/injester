"""huggingface sources: datasets on the Hugging Face Hub, downloaded as their own files.

Public datasets need no account. For gated or private ones, put HF_TOKEN in .env: it is
sent to huggingface.co only (the file CDN that downloads redirect to never gets it).

A download takes the dataset's files as the repo holds them (csv, parquet, json, …),
pinned to the commit that was listed, in their own folders. File and folder names come
from the dataset's owner, so each part is made safe before anything is written.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

import httpx

from injester import secrets
from injester.catalog.models import Route, Source, safe_part
from injester.net import Fetcher
from injester.sources.common import SourceError
from injester.sources.files import LARGE_BYTES, Confirm, as_fetcher, finish, human, stream_download

HUB = "https://huggingface.co"
API = f"{HUB}/api"
SKIP = {".gitattributes"}  # git plumbing, not data
GATED = "it may be gated or private: accept its terms on huggingface.co and put HF_TOKEN in .env"


def handle(dataset: str) -> str:
    """Accept owner/name or a huggingface.co/datasets/owner/name link."""
    d = dataset.strip().rstrip("/")
    if "huggingface.co/datasets/" in d:
        d = d.split("huggingface.co/datasets/", 1)[1]
    parts = d.split("/")
    if len(parts) < 2 or not all(p not in ("", ".", "..") for p in parts[:2]):
        raise SourceError(f"Hugging Face dataset should look like owner/name, got {dataset!r}")
    return f"{parts[0]}/{parts[1]}"


def _url_path(ds: str) -> str:
    """owner/name for a URL path, each part quoted (an id from search results is data)."""
    return "/".join(quote(p, safe="") for p in ds.split("/", 1))


def looks_like_dataset(text: str) -> bool:
    """owner/name or a huggingface.co/datasets link, as opposed to search words."""
    t = text.strip()
    if "huggingface.co/datasets/" in t:
        return True
    return " " not in t and t.count("/") == 1 and all(t.split("/"))


def _headers() -> dict[str, str]:
    token = secrets.get("HF_TOKEN")
    return {"Authorization": f"Bearer {token}"} if token else {}


def info(dataset: str, client: Fetcher | httpx.Client) -> dict[str, Any]:
    """The dataset's commit, license and files (name and size)."""
    net = as_fetcher(client)
    ds = handle(dataset)
    resp = net.get(f"{API}/datasets/{_url_path(ds)}", params={"blobs": "true"}, headers=_headers())
    if resp.status in (401, 403, 404):
        raise SourceError(f"Hugging Face dataset {ds!r} not found: {GATED}", status=resp.status)
    net.check(resp)
    data = resp.json()
    files = [
        {"name": str(f.get("rfilename") or ""), "bytes": int(f.get("size") or 0)}
        for f in data.get("siblings") or []
        if f.get("rfilename") and f.get("rfilename") not in SKIP
    ]
    return {"sha": str(data.get("sha") or "main"), "files": files}


def _plain(name: str) -> bool:
    """A repo path with no '..', '.', empty part, backslash or leading '/'."""
    parts = name.split("/")
    return "\\" not in name and all(p and p not in (".", "..") for p in parts)


def _local(dest_dir: Path, name: str) -> Path:
    """Where a repo file goes: each part made safe (no '..', no absolute paths)."""
    parts = [safe_part(p, "part") for p in PurePosixPath(name).parts if p not in ("/", "")]
    return dest_dir.joinpath(*parts) if parts else dest_dir / "file"


def fetch_huggingface(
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
        meta = info(ds, net)
        files = meta["files"]
        wanted = [
            f
            for f in files
            if not route.file or route.file in (f["name"], PurePosixPath(f["name"]).name)
        ]
        if route.file and not wanted:
            names = ", ".join(f["name"] for f in files[:30])
            raise SourceError(f"{route.file!r} isn't in {ds}. Files: {names}")
        odd = [f for f in wanted if not _plain(f["name"])]
        if odd:  # the Hub never lists these; never request or write them
            notes.append(f"Skipped {len(odd)} file(s) with a path that isn't plain")
            wanted = [f for f in wanted if _plain(f["name"])]
        if not wanted:
            raise SourceError(f"{ds} has no files to download")
        size = sum(f["bytes"] for f in wanted)
        notes.append(f"Hugging Face {ds}: {len(wanted)} file(s), {human(size)}")
        if size > LARGE_BYTES and confirm is not None and not confirm(size):
            raise SourceError("Cancelled: download not started.")
        saved: list[Path] = []
        for f in wanted:
            final = _local(dest_dir, f["name"])
            if final in saved:  # two names that become one after making them safe
                final = final.with_name(f"{len(saved) + 1}-{final.name}")
            path = stream_download(
                net,
                f"{HUB}/datasets/{_url_path(ds)}/resolve/{meta['sha']}/{quote(f['name'])}",
                final.parent,
                headers=_headers(),
                confirm=None,  # already asked, using the sizes the Hub reports
                fallback_name=final.name,
                label=f"Hugging Face · {f['name']}",
            )
            if path != final:
                path.replace(final)
            saved.append(final)
    except httpx.HTTPError as exc:
        raise SourceError(f"Hugging Face download failed: {exc}") from exc
    finally:
        net.close()
    return finish(saved, route, notes)


def _tag(tags: list[str], prefix: str) -> str:
    return next((t.split(":", 1)[1] for t in tags if t.startswith(prefix + ":")), "")


def search(
    words: str, client: Fetcher | httpx.Client, url: str | None = None
) -> tuple[list[dict[str, Any]], str | None]:
    """The Hub's own dataset search, most downloaded first: (results, the next page's URL)."""
    net = as_fetcher(client)
    if url is None:
        resp = net.get(
            f"{API}/datasets",
            params={"search": words, "limit": 20, "sort": "downloads", "direction": -1},
            headers=_headers(),
        )
    else:
        resp = net.get(url, headers=_headers())
    net.check(resp)
    try:
        data = resp.json()
    except ValueError as exc:
        raise SourceError("Hugging Face's search didn't answer with JSON") from exc
    if not isinstance(data, list):
        raise SourceError(f"Hugging Face: {data.get('error') or data}")
    out = []
    for d in data:
        ref = str(d.get("id") or "")
        if "/" not in ref:
            continue
        tags = [str(t) for t in d.get("tags") or []]
        about = " ".join(str(d.get("description") or "").split())
        out.append(
            {
                "ref": ref,
                "title": about,
                "rows": _tag(tags, "size_categories"),
                "downloads": int(d.get("downloads") or 0),
                "likes": int(d.get("likes") or 0),
                "updated": str(d.get("lastModified") or "")[:10],
                "license": _tag(tags, "license"),
                "gated": bool(d.get("gated")),
            }
        )
    link = {k.lower(): v for k, v in resp.headers.items()}.get("link", "")
    return out, _next_link(link)


def _next_link(header: str) -> str | None:
    """The rel="next" URL of a Link header, kept only when it stays on the Hub."""
    for part in header.split(","):
        if 'rel="next"' in part and "<" in part and ">" in part:
            url = part[part.index("<") + 1 : part.index(">")]
            return url if url.startswith(f"{API}/datasets?") else None
    return None
