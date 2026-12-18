"""file and kaggle sources: stream a download to disk, unzip, convert CSVs."""

from __future__ import annotations

import codecs
import csv
import os
import re
import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from injester.catalog.models import Route, Source
from injester.export.writers import EXPORT_DELIMITER, EXPORT_ENCODING
from injester.net import Fetcher, StreamResp
from injester.sources.common import SourceError, apply_auth, fill_url

LARGE_BYTES = 100 * 1024 * 1024
CHUNK = 1024 * 256
TABULAR = {".csv", ".tsv", ".txt"}

Confirm = Callable[[int], bool]  # size in bytes -> go ahead?


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _filename(resp: StreamResp, fallback: str) -> str:
    disposition = resp.headers.get("content-disposition", "")
    match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)\"?", disposition, re.I)
    name = unquote(match.group(1)) if match else PurePosixPath(urlparse(str(resp.url)).path).name
    name = re.sub(r"[^\w.\-]+", "_", name).strip("._") or fallback
    return name


def as_fetcher(client: Fetcher | httpx.Client | None, level: int | None = None) -> Fetcher:
    """Tests pass an httpx client (a level 2 fetcher); real runs pass a level."""
    if isinstance(client, Fetcher):
        return client
    return Fetcher(2 if client is not None else level, client=client)


def stream_download(
    client: Fetcher | httpx.Client,
    url: str,
    dest_dir: Path,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    auth: tuple[str, str] | None = None,
    confirm: Confirm | None = None,
    fallback_name: str = "download",
    label: str = "",
) -> Path:
    """Download url into dest_dir with a progress bar. Returns the saved file."""
    net = as_fetcher(client)
    dest_dir.mkdir(parents=True, exist_ok=True)
    with net.stream(url, params=params, headers=headers, auth=auth) as resp:
        if resp.status >= 400:
            net.check(resp, resp.peek(30000))
        size = int(resp.headers.get("content-length") or 0)
        if size > LARGE_BYTES and confirm is not None and not confirm(size):
            raise SourceError("Cancelled: download not started.")
        name = _filename(resp, fallback_name)
        target = dest_dir / name
        part = target.with_name(target.name + ".part")
        columns = [
            TextColumn("[bold]{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
        ]
        try:
            with Progress(*columns, transient=True) as progress, part.open("wb") as f:
                task = progress.add_task(label or name, total=size or None)
                for chunk in resp.iter_bytes():
                    f.write(chunk)
                    progress.update(task, advance=len(chunk))
        except BaseException:
            part.unlink(missing_ok=True)
            raise
    os.replace(part, target)
    return target


def extract(zip_path: Path, dest_dir: Path, only: str | None = None) -> list[Path]:
    """Unzip safely (no paths outside dest_dir). Keeps only `only` if given."""
    out: list[Path] = []
    root = dest_dir.resolve()
    with zipfile.ZipFile(zip_path) as z:
        members = [m for m in z.infolist() if not m.is_dir()]
        if only:
            members = [m for m in members if PurePosixPath(m.filename).name == only]
            if not members:
                names = ", ".join(PurePosixPath(m.filename).name for m in z.infolist())
                raise SourceError(f"{only!r} isn't in the download. Files: {names}")
        for m in members:
            target = (dest_dir / m.filename).resolve()
            if root not in target.parents:
                continue  # zip-slip guard
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst, CHUNK)
            out.append(target)
    zip_path.unlink()
    return out


def sniff(path: Path, encoding: str | None, delimiter: str | None) -> tuple[str, str]:
    """Guess a CSV's encoding and delimiter from its first 64 KB."""
    raw = path.open("rb").read(65536)
    if encoding is None:
        if raw.startswith(codecs.BOM_UTF8):
            encoding = "utf-8-sig"
        else:
            sample = raw[: raw.rfind(b"\n") + 1] or raw
            for candidate in ("utf-8", "cp1252", "latin-1"):
                try:
                    sample.decode(candidate)
                    encoding = candidate
                    break
                except UnicodeDecodeError:
                    continue
    if delimiter is None:
        text = raw.decode(encoding or "latin-1", errors="replace")
        lines = text.splitlines()[:50]
        try:
            delimiter = csv.Sniffer().sniff("\n".join(lines), delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    return encoding or "utf-8", delimiter


def _decodes(path: Path, encoding: str) -> bool:
    """Does the start of the file decode with this encoding (an unknown name: no)?"""
    raw = path.open("rb").read(65536)
    sample = raw[: raw.rfind(b"\n") + 1] or raw
    try:
        sample.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        return False
    return True


def convert_csv(path: Path, encoding: str | None, delimiter: str | None) -> str | None:
    """Rewrite a CSV with the export settings, streaming. Returns a note, or None."""
    declared_note = ""
    if encoding is not None and not _decodes(path, encoding):
        declared_note = f"isn't {encoding} as declared; "
        encoding = None  # trust the bytes, not the setting
    enc, delim = sniff(path, encoding, delimiter)
    same_enc = codecs.lookup(enc).name == codecs.lookup(EXPORT_ENCODING).name
    if same_enc and delim == EXPORT_DELIMITER:
        return f"{path.name}: {declared_note}read as {enc}" if declared_note else None
    tmp = path.with_name(path.name + ".tmp")
    with (
        path.open("r", encoding=enc, newline="", errors="replace") as src,
        tmp.open("w", encoding=EXPORT_ENCODING, newline="") as dst,
    ):
        writer = csv.writer(dst, delimiter=EXPORT_DELIMITER)
        for row in csv.reader(src, delimiter=delim):
            writer.writerow(row)
    os.replace(tmp, path)
    return (
        f"{path.name}: {declared_note}converted from {enc} {_delim_name(delim)} "
        f"to {EXPORT_ENCODING} {_delim_name(EXPORT_DELIMITER)}"
    )


def _delim_name(delim: str) -> str:
    return {"\t": "tabs", ",": "commas", ";": "semicolons", "|": "pipes"}.get(delim, f"'{delim}'")


def _as_csv(path: Path) -> Path:
    """A .tsv converted to another delimiter is no longer a TSV: name it .csv (unless a
    file of that name is already there)."""
    if path.suffix.lower() != ".tsv" or EXPORT_DELIMITER == "\t":
        return path
    target = path.with_suffix(".csv")
    if target.exists():
        return path
    path.rename(target)
    return target


def finish(files: list[Path], route: Route, notes: list[str]) -> list[Path]:
    """Unzip zips, then convert tabular files when route.convert is on."""
    out: list[Path] = []
    for f in files:
        if zipfile.is_zipfile(f):
            out += extract(f, f.parent, route.file)
        else:
            out.append(f)
    if route.convert:
        for i, f in enumerate(out):
            if f.suffix.lower() in TABULAR:
                note = convert_csv(f, route.encoding, route.delimiter)
                if note:
                    notes.append(note)
                    out[i] = _as_csv(f)
    return out


def fetch_file(
    source: Source,
    route: Route,
    dest_dir: Path,
    params: dict[str, Any],
    confirm: Confirm | None,
    notes: list[str],
    client: httpx.Client | None = None,
    level: int | None = None,
) -> list[Path]:
    url, query = fill_url(source.url_template(route), params)
    headers: dict[str, str] = {}
    auth = apply_auth(source.auth_spec(route), headers, query)
    with as_fetcher(client, level) as net:
        try:
            saved = stream_download(
                net,
                url,
                dest_dir,
                params=query or None,
                headers=headers,
                auth=auth,
                confirm=confirm,
                fallback_name=route.name,
                label=f"{source.name} · {route.label}",
            )
        except httpx.HTTPError as exc:
            raise SourceError(f"Download failed: {exc}") from exc
    return finish([saved], route, notes)
