"""A quick sanity check on a saved file: is it there, is it empty, does it look like
what its name says, or like garbage (garbled, encrypted, truncated)?"""

from __future__ import annotations

import codecs
import csv
import json
import math
import zipfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

HEAD = 1024 * 1024  # bytes sampled for the byte-level checks
TAIL = 64 * 1024
RANK = {"ok": 0, "note": 0, "warn": 1, "bad": 2}
VERDICT = {0: "OK", 1: "WARN", 2: "BAD"}

TEXT_KINDS = {"csv", "json", "jsonl", "xml", "md", "text"}
# Compressed or binary on purpose: high entropy there is normal.
BINARY_KINDS = {"parquet", "pdf", "zip", "gzip"}
SUFFIX_KIND = {
    ".csv": "csv",
    ".tsv": "csv",
    ".json": "json",
    ".geojson": "json",
    ".jsonl": "jsonl",
    ".ndjson": "jsonl",
    ".xml": "xml",
    ".parquet": "parquet",
    ".pdf": "pdf",
    ".md": "md",
    ".markdown": "md",
    ".txt": "text",
    ".zip": "zip",
    ".gz": "gzip",
}


@dataclass(frozen=True)
class Finding:
    level: str  # ok | note | warn | bad
    text: str


@dataclass
class Report:
    path: Path
    size: int = 0
    kind: str = "?"
    findings: list[Finding] = field(default_factory=list)

    def add(self, level: str, text: str) -> None:
        self.findings.append(Finding(level, text))

    @property
    def rank(self) -> int:
        return max((RANK[f.level] for f in self.findings), default=0)

    @property
    def verdict(self) -> str:
        return VERDICT[self.rank]


# ---- byte-level measures -------------------------------------------------------


def entropy(data: bytes) -> float:
    """Shannon entropy in bits per byte: ~4-5 for text, close to 8 for random or encrypted."""
    if not data:
        return 0.0
    n = len(data)
    return -sum(c / n * math.log2(c / n) for c in Counter(data).values())


def control_ratio(data: bytes) -> float:
    """Share of control bytes (NUL, BEL, …) that never appear in normal text."""
    if not data:
        return 0.0
    allowed = {9, 10, 12, 13}
    bad = sum(1 for b in data if (b < 32 and b not in allowed) or b == 127)
    return bad / len(data)


def _utf8_ok(data: bytes) -> bool:
    """Does the sample decode as UTF-8 (a character cut at the end is fine)?"""
    try:
        codecs.getincrementaldecoder("utf-8")().decode(data, final=False)
    except UnicodeDecodeError:
        return False
    return True


def sniff_kind(path: Path, head: bytes) -> str:
    kind = SUFFIX_KIND.get(path.suffix.lower())
    if kind:
        return kind
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PAR1"):
        return "parquet"
    if head.startswith(b"\x1f\x8b"):
        return "gzip"
    stripped = head.lstrip()
    if stripped[:1] in (b"{", b"["):
        return "json"
    if stripped[:5] == b"<?xml":
        return "xml"
    return "text" if control_ratio(head[:4096]) < 0.01 else "binary"


# ---- per-format checks -----------------------------------------------------------


def _check_csv(path: Path, r: Report) -> None:
    from injester.sources.files import sniff

    enc, delim = sniff(path, None, None)
    rows = widths = 0
    header = 0
    odd: list[int] = []
    n = 0
    with path.open("r", encoding=enc, newline="", errors="replace") as f:
        try:
            for n, row in enumerate(csv.reader(f, delimiter=delim), start=1):
                if not row or row == [""]:
                    continue
                if not header:
                    header = len(row)
                    continue
                rows += 1
                widths = max(widths, len(row))
                if len(row) != header:
                    odd.append(n)
        except csv.Error as exc:
            r.add("bad", f"CSV breaks after line {n}: {exc}")
            return
    shown = "tab" if delim == "\t" else repr(delim)
    if not header:
        r.add("bad", "no CSV content")
        return
    r.add("ok", f"{rows:,} rows × {header} columns ({enc}, delimiter {shown})")
    if rows == 0:
        r.add("warn", "header only, no data rows")
    if odd:
        first = ", ".join(str(n) for n in odd[:5])
        rows_word = "row doesn't" if len(odd) == 1 else "rows don't"
        more = "…" if len(odd) > 5 else ""
        r.add("warn", f"{len(odd):,} {rows_word} have {header} columns (line {first}{more})")


def _describe_json(data: object) -> tuple[str, bool]:
    if isinstance(data, list):
        return f"a list of {len(data):,} items", len(data) == 0
    if isinstance(data, dict):
        for key in ("data", "results", "items", "records", "features", "value"):
            if isinstance(data.get(key), list):
                inner = data[key]
                return f"an object; {key!r} holds {len(inner):,} items", len(inner) == 0
        return f"an object with {len(data):,} keys", len(data) == 0
    return f"a single {type(data).__name__}", data in (None, "")


def _check_json(path: Path, r: Report) -> None:
    try:
        with path.open("r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except UnicodeDecodeError:
        r.add("bad", "not UTF-8 text, so not valid JSON")
        return
    except json.JSONDecodeError as exc:
        where = "at the very end (cut short?)" if exc.pos >= r.size - 2 else f"at line {exc.lineno}"
        r.add("bad", f"JSON doesn't parse {where}: {exc.msg}")
        return
    what, empty = _describe_json(data)
    r.add("ok", f"valid JSON: {what}")
    if empty:
        r.add("warn", "the JSON holds no data")


def _check_jsonl(path: Path, r: Report) -> None:
    count = 0
    with path.open("r", encoding="utf-8-sig", errors="replace") as f:
        for n, line in enumerate(f, start=1):
            if not line.strip():
                continue
            try:
                json.loads(line)
            except json.JSONDecodeError as exc:
                r.add("bad", f"line {n} isn't JSON: {exc.msg}")
                return
            count += 1
    r.add("ok" if count else "warn", f"{count:,} JSON lines")


def _check_xml(path: Path, r: Report) -> None:
    from lxml import etree

    elements = 0
    try:
        # No entity expansion, DTD or network: a hostile file can't blow up the check.
        for _event, el in etree.iterparse(
            str(path),
            events=("end",),
            resolve_entities=False,
            load_dtd=False,
            no_network=True,
        ):
            elements += 1
            el.clear()
    except etree.XMLSyntaxError as exc:
        r.add("bad", f"XML doesn't parse: {exc}")
        return
    r.add("ok" if elements > 1 else "warn", f"valid XML, {elements:,} elements")


def _check_parquet(path: Path, r: Report, head: bytes, tail: bytes) -> None:
    if not head.startswith(b"PAR1"):
        r.add("bad", "no PAR1 marker at the start: not a Parquet file")
        return
    if not tail.endswith(b"PAR1") or r.size < 12:
        r.add("bad", "no PAR1 marker at the end: the file is cut short")
        return
    footer = int.from_bytes(tail[-8:-4], "little")
    if footer <= 0 or footer > r.size - 12:
        r.add("bad", f"footer length {footer:,} doesn't fit the file: damaged")
        return
    r.add("ok", f"Parquet markers and footer ({footer:,} bytes) look right")


def _check_pdf(path: Path, r: Report, head: bytes, tail: bytes) -> None:
    if not head.startswith(b"%PDF-"):
        r.add("bad", "no %PDF header: not a PDF")
        return
    version = head[5:8].decode("ascii", "replace")
    if b"%%EOF" not in tail[-2048:]:
        r.add("warn", f"PDF {version} without %%EOF at the end: may be cut short")
    else:
        r.add("ok", f"PDF {version}, header and end marker present")
    if b"/Encrypt" in head or b"/Encrypt" in tail:
        r.add("note", "the PDF is password-protected or encrypted")


def _check_zip(path: Path, r: Report) -> None:
    import zlib

    try:
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
            count = len(z.infolist())
    except (zipfile.BadZipFile, OSError, zlib.error, EOFError) as exc:
        r.add("bad", f"zip can't be opened: {exc}")
        return
    except RuntimeError as exc:  # encrypted members
        r.add("note", f"zip is encrypted: {exc}")
        return
    if bad:
        r.add("bad", f"zip member {bad!r} is damaged")
    else:
        r.add("ok" if count else "warn", f"zip with {count:,} files, all intact")


def _check_gzip(path: Path, r: Report) -> None:
    import gzip
    import zlib

    try:
        with gzip.open(path, "rb") as f:
            while f.read(1024 * 1024):
                pass
    except (OSError, EOFError, zlib.error) as exc:
        r.add("bad", f"gzip is damaged or cut short: {exc}")
        return
    r.add("ok", "gzip stream is intact")


def _check_text(path: Path, r: Report) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")()
    lines = 0
    with path.open("rb") as f:
        try:
            while chunk := f.read(1024 * 1024):
                lines += decoder.decode(chunk).count("\n")
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            r.add("warn", "not valid UTF-8 (another encoding, or damaged)")
            return
    r.add("ok", f"UTF-8 text, {lines + 1:,} lines")


# ---- the check -------------------------------------------------------------------


def _read_ends(path: Path, size: int) -> tuple[bytes, bytes]:
    with path.open("rb") as f:
        head = f.read(HEAD)
        if size <= HEAD:
            return head, head[-TAIL:]
        f.seek(max(size - TAIL, 0))
        return head, f.read()


def _blank(path: Path, size: int) -> str | None:
    """'zeros' or 'whitespace' if that's all the file holds (read in full only when needed)."""
    kinds = {"zeros": b"\x00", "whitespace": b" \t\r\n\x0b\x0c"}
    with path.open("rb") as f:
        candidates = set(kinds)
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            for k in list(candidates):
                if chunk.strip(kinds[k]):
                    candidates.discard(k)
            if not candidates:
                return None
    return next(iter(candidates), None)


def _blank_head(head: bytes, size: int) -> str | None:
    """Like _blank, for a file small enough to be all in `head`."""
    if size > len(head):
        return None
    if not head.strip(b"\x00"):
        return "zeros"
    if not head.strip(b" \t\r\n\x0b\x0c"):
        return "whitespace"
    return None


def check(path: Path, deep: bool = True) -> Report:
    """deep=False: only the byte-level checks on the file's start and end (fast for any
    size; used for integrity scores after each download)."""
    r = Report(path)
    if not path.exists():
        r.add("bad", "file not found")
        return r
    if path.is_dir():
        r.add("bad", "this is a folder, not a file")
        return r
    try:
        r.size = path.stat().st_size
        head, tail = _read_ends(path, r.size)
    except OSError as exc:
        r.add("bad", f"can't read it: {exc.strerror or exc}")
        return r
    named = path  # the name that tells the format
    if path.suffix in (".part", ".tmp"):
        r.add("warn", "an unfinished download (inJester was stopped while saving it)")
        named = path.with_suffix("")
    if r.size == 0:
        r.add("bad", "empty: 0 bytes")
        return r
    blank = _blank(path, r.size) if deep else _blank_head(head, r.size)
    if blank:
        r.add("bad", f"holds nothing but {blank}")
        return r

    r.kind = sniff_kind(named, head)
    bits = entropy(head)
    ctrl = control_ratio(head)
    text = r.kind in TEXT_KINDS
    if text and ctrl > 0.05:
        r.add("bad", f"{ctrl:.0%} control bytes: binary or garbled, not {r.kind}")
    if bits > 7.5:
        if r.kind in BINARY_KINDS:
            r.add("note", f"entropy {bits:.2f} bits/byte (normal for compressed {r.kind})")
        else:
            r.add("bad", f"entropy {bits:.2f} bits/byte: looks encrypted, compressed or random")
    elif text and not _utf8_ok(head) and r.kind != "csv":
        r.add("warn", "the start isn't valid UTF-8")
    if r.rank == 2 or not deep:
        return r  # garbage: parsing it would only add noise

    real = path
    try:
        if r.kind == "csv":
            _check_csv(real, r)
        elif r.kind == "json":
            _check_json(real, r)
        elif r.kind == "jsonl":
            _check_jsonl(real, r)
        elif r.kind == "xml":
            _check_xml(real, r)
        elif r.kind == "parquet":
            _check_parquet(real, r, head, tail)
        elif r.kind == "pdf":
            _check_pdf(real, r, head, tail)
        elif r.kind == "zip":
            _check_zip(real, r)
        elif r.kind == "gzip":
            _check_gzip(real, r)
        elif r.kind in ("md", "text"):
            _check_text(real, r)
        else:
            r.add("note", f"unknown format; entropy {bits:.2f} bits/byte")
    except OSError as exc:
        r.add("bad", f"read failed: {exc.strerror or exc}")
    return r


def lines(r: Report) -> Iterator[tuple[str, str]]:
    """(level, text) pairs for display, the verdict first."""
    from injester.sources.files import human

    yield {0: "ok", 1: "warn", 2: "bad"}[r.rank], f"{r.verdict}  {r.path.name}"
    if r.kind != "?":
        yield "dim", f"{human(r.size)} · {r.kind}"
    for f in r.findings:
        yield f.level, f.text
