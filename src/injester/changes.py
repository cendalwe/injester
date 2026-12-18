"""Change reports: what changed between the recorded versions of one file.

Tabular files (CSV, JSON lists of records, JSON lines) are compared row by row: rows
are matched by a key column when one identifies every row in both versions, so a row
whose values changed shows as modified (with before / after), not as one removed and
one added. Rows whose date lies more than a year before the change are called out:
quiet edits to old records are what an investigation usually wants to see first.
Other text files get a line diff; binary files get sizes and hashes.
"""

from __future__ import annotations

import codecs
import csv
import difflib
import hashlib
import io
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path

from injester import history
from injester._meta import __version__
from injester.catalog.models import safe_part
from injester.check import SUFFIX_KIND

OLD_RECORD = timedelta(days=365)
ID_LIKE = re.compile(r"(?i)^(id|key|code|uuid|guid|.*[_\-. ]id|id[_\-. ].*|.*Id|.*ID)$")
DATE_NAME = re.compile(r"(?i)(date|data|dt|day|dia|time|when|period|mes|month|year|ano)")
DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%Y-%m",
    "%Y%m%d",
)


# ---- reading versions as tables ----------------------------------------------------


@dataclass
class Table:
    columns: list[str]
    rows: list[dict[str, str]]


def _text(data: bytes) -> str:
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", errors="replace")
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _records_table(records: list) -> Table | None:
    if not records or not all(isinstance(r, dict) for r in records):
        return None
    from injester.export.flatten import columns, flatten_row

    flat = [flatten_row(r) for r in records]
    cols = columns(flat)
    return Table(cols, [{c: _cell(r.get(c)) for c in cols} for r in flat])


def load_table(data: bytes, kind: str) -> Table | None:
    """The version as rows, or None when it isn't tabular (or doesn't parse)."""
    if not data:
        return None
    text = _text(data)
    try:
        if kind == "csv":
            sample = "\n".join(text.splitlines()[:50])
            try:
                delim = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
            except csv.Error:
                delim = ","
            reader = [r for r in csv.reader(io.StringIO(text), delimiter=delim) if r and r != [""]]
            if not reader:
                return None
            header = [h.strip() or f"column {i + 1}" for i, h in enumerate(reader[0])]
            rows = []
            for r in reader[1:]:
                rows.append({h: (r[i] if i < len(r) else "") for i, h in enumerate(header)})
            return Table(header, rows)
        if kind == "json":
            data_ = json.loads(text)
            if isinstance(data_, dict):
                inner = next(
                    (
                        data_[k]
                        for k in ("data", "results", "items", "records", "features", "value")
                        if isinstance(data_.get(k), list)
                    ),
                    None,
                )
                data_ = inner if inner is not None else data_
            return _records_table(data_) if isinstance(data_, list) else None
        if kind == "jsonl":
            return _records_table([json.loads(ln) for ln in text.splitlines() if ln.strip()])
    except (json.JSONDecodeError, csv.Error, ValueError):
        return None
    return None


# ---- comparing two tables --------------------------------------------------------------


def _mostly_decimals(values: list[str]) -> bool:
    nums = [v for v in values if re.fullmatch(r"-?\d+[.,]\d+", v.strip())]
    return len(nums) > len(values) / 2


def _unique(t: Table, cols: tuple[str, ...]) -> bool:
    keys = [tuple(r.get(c, "") for c in cols) for r in t.rows]
    return len(set(keys)) == len(keys) and all(any(k) for k in keys)


def pick_key(a: Table, b: Table) -> tuple[str, ...] | None:
    """Columns that identify every row in both versions: id-like names first."""
    common = [c for c in a.columns if c in b.columns]
    if not common or not a.rows or not b.rows:
        return None
    ordered = sorted(common, key=lambda c: (0 if ID_LIKE.match(c) else 1, common.index(c)))
    candidates = [c for c in ordered if not _mostly_decimals([r.get(c, "") for r in a.rows[:500]])]
    for c in candidates:
        if _unique(a, (c,)) and _unique(b, (c,)):
            return (c,)
    for pair in combinations(candidates[:6], 2):
        if _unique(a, pair) and _unique(b, pair):
            return pair
    return None


def parse_date(value: str, fmt: str | None = None) -> datetime | None:
    """A date from one cell; with fmt (the column's format) only that format is tried."""
    v = value.strip()
    if not v or len(v) > 32:
        return None
    v = v.replace("Z", "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T.*", v):
        v = v[:19]
    for f in (fmt,) if fmt else DATE_FORMATS:
        try:
            return datetime.strptime(v, f).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _readable(fmt: str | None) -> str:
    """%m/%d/%Y -> month/day/year, for the report."""
    if not fmt:
        return "?"
    names = {"%Y": "year", "%m": "month", "%d": "day", "%H": "hour", "%M": "minute", "%S": "second"}
    for code, name in names.items():
        fmt = fmt.replace(code, name)
    return fmt


def date_format(t: Table, column: str) -> str | None:
    """The one format that reads the most values of the column, so 03/04/2024 is read
    the same way as the 12/31/2023 next to it (month first) or 31/12/2023 (day first)."""
    values = [r[column] for r in t.rows[:300] if r.get(column, "").strip()]
    best, best_n = None, 0
    for fmt in DATE_FORMATS:
        n = sum(1 for v in values if parse_date(v, fmt))
        if n > best_n:
            best, best_n = fmt, n
    return best


def date_column(t: Table) -> str | None:
    """The column that dates each row: most values parse as dates; date-like names first."""
    best: tuple[int, int, str] | None = None
    for i, c in enumerate(t.columns):
        values = [r[c] for r in t.rows[:300] if r.get(c, "").strip()]
        if len(values) < 1 or re.fullmatch(r"\d{4}", values[0].strip()):
            continue
        parsed = sum(1 for v in values if parse_date(v))
        if parsed >= 0.8 * len(values):
            rank = (0 if DATE_NAME.search(c) else 1, i, c)
            best = min(best, rank) if best else rank
    return best[2] if best else None


def _number(value: str) -> float | None:
    v = value.strip().replace(" ", "")
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", v):
        v = v.replace(",", "")
    try:
        return float(v)
    except ValueError:
        return None


@dataclass
class Diff:
    key: tuple[str, ...] | None
    added_cols: list[str] = field(default_factory=list)
    removed_cols: list[str] = field(default_factory=list)
    added: list[dict[str, str]] = field(default_factory=list)
    removed: list[dict[str, str]] = field(default_factory=list)
    modified: list[tuple[dict[str, str], dict[str, str], list[str]]] = field(default_factory=list)
    rows_before: int = 0
    rows_after: int = 0

    @property
    def empty(self) -> bool:
        return not (
            self.added or self.removed or self.modified or self.added_cols or self.removed_cols
        )


def compare(a: Table, b: Table) -> Diff:
    key = pick_key(a, b)
    common = [c for c in a.columns if c in b.columns]
    d = Diff(
        key,
        added_cols=[c for c in b.columns if c not in a.columns],
        removed_cols=[c for c in a.columns if c not in b.columns],
        rows_before=len(a.rows),
        rows_after=len(b.rows),
    )
    if key:
        before = {tuple(r.get(c, "") for c in key): r for r in a.rows}
        after = {tuple(r.get(c, "") for c in key): r for r in b.rows}
        d.removed = [r for k, r in before.items() if k not in after]
        d.added = [r for k, r in after.items() if k not in before]
        for k, old in before.items():
            new = after.get(k)
            if new is not None:
                changed = [c for c in common if old.get(c, "") != new.get(c, "")]
                if changed:
                    d.modified.append((old, new, changed))
        return d
    as_tuple = lambda r: tuple(r.get(c, "") for c in common)  # noqa: E731
    ca, cb = Counter(map(as_tuple, a.rows)), Counter(map(as_tuple, b.rows))
    for row, n in (ca - cb).items():
        d.removed += [dict(zip(common, row, strict=True))] * n
    for row, n in (cb - ca).items():
        d.added += [dict(zip(common, row, strict=True))] * n
    return d


# ---- the summary /check shows -----------------------------------------------------------


@dataclass(frozen=True)
class Summary:
    versions: list[history.Version]

    @property
    def changes(self) -> int:
        return len(self.versions) - 1

    def line(self) -> str:
        first = self.versions[0].when.astimezone().strftime("%Y-%m-%d")
        last = self.versions[-1].when.astimezone().strftime("%Y-%m-%d %H:%M")
        n = self.changes
        return (
            f"changed {n} time{'s' if n > 1 else ''} since {first} "
            f"(last change {last}), per inJester's change history"
        )


def summary(path: Path) -> Summary | None:
    """The file's history, if it has at least one change (two versions)."""
    try:
        found = history.versions(path)
    except history.HistoryError:
        return None
    return Summary(found) if len(found) >= 2 else None


# ---- the markdown report ---------------------------------------------------------------


MD_SPECIAL = re.compile(r"([\\`*_\[\]!|~#])")


def _md(value: str) -> str:
    """A value from the data as inert Markdown text: no HTML, links, images or code spans
    (the source controls these values, and the report may be opened in a viewer)."""
    v = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    v = MD_SPECIAL.sub(r"\\\1", v).replace("\r", " ").replace("\n", " ")
    return v if v.strip() else "∅"


def _code(value: str) -> str:
    """Text for inside a `code span`: no backticks or line breaks to close it early."""
    return value.replace("`", "'").replace("\r", " ").replace("\n", " ")


def _table(columns: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(_md(c) for c in columns) + " |"]
    out.append("|" + "---|" * len(columns))
    out += ["| " + " | ".join(_md(v) for v in r) + " |" for r in rows]
    return out


def _when(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _kind_of(path: Path) -> str:
    return SUFFIX_KIND.get(path.suffix.lower(), "text")


def _delta(old: str, new: str) -> str:
    a, b = _number(old), _number(new)
    if a is None or b is None:
        return "—"
    diff = b - a
    text = f"{diff:+,.6g}"
    if a:
        text += f" ({diff / abs(a):+.1%})"
    return text


def _key_text(row: dict[str, str], key: tuple[str, ...] | None) -> str:
    if not key:
        return ""
    return ", ".join(f"{c}={row.get(c, '')}" for c in key)


def _old_rows(d: Diff, date_col: str | None, fmt: str | None, changed_at: datetime):
    """(what happened, row, date) for removed and modified rows dated a year or more back."""
    if not date_col:
        return []
    limit = changed_at - OLD_RECORD
    out = []
    for r in d.removed:
        when = parse_date(r.get(date_col, ""), fmt)
        if when and when < limit:
            out.append(("removed", r, when, []))
    for old, _new, cols in d.modified:
        when = parse_date(old.get(date_col, ""), fmt)
        if when and when < limit:
            out.append(("modified", old, when, cols))
    return out


def _counts(d: Diff) -> str:
    parts = []
    if d.added:
        parts.append(f"{len(d.added):,} added")
    if d.removed:
        parts.append(f"{len(d.removed):,} removed")
    if d.modified:
        parts.append(f"{len(d.modified):,} modified")
    if d.added_cols or d.removed_cols:
        parts.append(f"{len(d.added_cols)} column(s) added, {len(d.removed_cols)} removed")
    return ", ".join(parts) or "no row changes (formatting or order only)"


def _section_table_change(
    n: int,
    d: Diff,
    date_col: str | None,
    fmt: str | None,
    changed_at: datetime,
    out: list[str],
) -> int:
    """Write one change's details; returns how many old records it touched."""
    out.append(
        f"Rows: {d.rows_before:,} → {d.rows_after:,}. "
        + (
            f"Rows matched by the key column(s) **{', '.join(d.key)}**."
            if d.key
            else "No column identifies every row, so rows are compared whole: an edited row "
            "shows as one removed and one added."
        )
    )
    out.append("")
    if d.empty:
        out += ["The data is the same; only formatting, order or encoding changed.", ""]
        return 0
    if d.added_cols or d.removed_cols:
        out.append(f"### {n}.1 Columns")
        out += [f"- added: `{_code(c)}`" for c in d.added_cols]
        out += [f"- removed: `{_code(c)}`" for c in d.removed_cols]
        out.append("")
    old = _old_rows(d, date_col, fmt, changed_at)
    if old:
        out += [
            f"### ⚠ Records dated more than a year before this change ({len(old):,})",
            "",
            f"Dated by the column `{_code(date_col or '')}`. These rows describe the past and "
            "were removed or edited afterwards: the first place to look.",
            "",
        ]
        rows = []
        for what, row, _when, cols in old:
            rows.append(
                [what, row.get(date_col, ""), _key_text(row, d.key), ", ".join(cols) or "—"]
            )
        out += _table(["change", "record date", "key", "columns changed"], rows)
        out.append("")
    cols = [c for c in (d.removed[0] if d.removed else d.added[0] if d.added else {})]
    if d.removed:
        out += [f"### Removed rows ({len(d.removed):,})", ""]
        out += _table(cols, [[r.get(c, "") for c in cols] for r in d.removed])
        out.append("")
    if d.added:
        cols = list(d.added[0])
        out += [f"### Added rows ({len(d.added):,})", ""]
        out += _table(cols, [[r.get(c, "") for c in cols] for r in d.added])
        out.append("")
    if d.modified:
        out += [f"### Modified rows ({len(d.modified):,})", ""]
        for before, after, changed in d.modified:
            out.append(f"**{_md(_key_text(before, d.key))}**")
            out.append("")
            out += _table(
                ["column", "before", "after", "difference"],
                [
                    [
                        c,
                        before.get(c, ""),
                        after.get(c, ""),
                        _delta(before.get(c, ""), after.get(c, "")),
                    ]
                    for c in changed
                ],
            )
            out.append("")
    return len(old)


def _section_text_change(a: bytes, b: bytes, name: str, out: list[str]) -> None:
    diff = list(
        difflib.unified_diff(
            _text(a).splitlines(),
            _text(b).splitlines(),
            "before/" + name,
            "after/" + name,
            lineterm="",
        )
    )
    if not diff:
        out += ["The text is the same; only line endings or encoding changed.", ""]
        return
    plus = sum(1 for ln in diff if ln.startswith("+") and not ln.startswith("+++"))
    minus = sum(1 for ln in diff if ln.startswith("-") and not ln.startswith("---"))
    longest = max((len(m) for ln in diff for m in re.findall(r"`+", ln)), default=0)
    fence = "`" * max(3, longest + 1)  # the data can't close a fence longer than its own runs
    out += [f"{plus:,} line(s) added, {minus:,} removed.", "", fence + "diff", *diff, fence, ""]


def report(path: Path, cwd: Path, now: datetime | None = None) -> Path:
    """Write the change report for this file into cwd; returns the report's path."""
    now = now or datetime.now(timezone.utc)
    found = history.versions(path)
    if len(found) < 2:
        raise history.HistoryError("this file has no recorded changes")
    kind = _kind_of(path)
    blobs = [history.content(v, path) for v in found]
    tables = [load_table(b, kind) for b in blobs]
    tabular = all(t is not None for t, v in zip(tables, found, strict=True) if v.size is not None)
    latest = found[-1]
    date_col = next((date_column(t) for t in reversed(tables) if t is not None), None)
    date_fmt = next(
        (
            date_format(t, date_col)
            for t in reversed(tables)
            if t is not None and date_col and date_col in t.columns
        ),
        None,
    )

    out = [f"# Change report: {path.name}", ""]
    facts = [
        ("File", f"`{path.resolve()}`"),
        ("Source", _md(latest.field("source"))),
        ("Dataset", _md(latest.field("dataset"))),
        ("Values", _md(latest.field("values"))),
        ("URL", f"`{_code(latest.field('url'))}`" if latest.field("url") else ""),
        ("Versions", f"{len(found)} ({len(found) - 1} change(s))"),
        ("First recorded", _when(found[0].when)),
        ("Last change", _when(latest.when)),
        ("Report written", f"{_when(now)} by inJester {__version__}"),
    ]
    out += [f"- **{k}:** {v}" for k, v in facts if v]
    out.append("")

    # one pass for the details, so the summary at the top can quote their counts
    details: list[str] = []
    summary_lines: list[str] = []
    old_total = 0
    for i in range(1, len(found)):
        prev, cur = found[i - 1], found[i]
        details += [f"## Change {i}: version {i} → {i + 1}, {_when(cur.when)}", ""]
        if cur.size is None:
            details += ["The file was **removed**: the new download no longer had it.", ""]
            summary_lines.append(f"- **{_when(cur.when)}** — file removed from the download")
            continue
        if tabular and tables[i - 1] is not None and tables[i] is not None:
            d = compare(tables[i - 1], tables[i])
            old = _section_table_change(i, d, date_col, date_fmt, cur.when, details)
            old_total += old
            flag = f"; **{old} record(s) dated over a year earlier**" if old else ""
            summary_lines.append(f"- **{_when(cur.when)}** — {_counts(d)}{flag}")
        elif kind in ("csv", "json", "jsonl", "xml", "md", "text"):
            _section_text_change(blobs[i - 1], blobs[i], path.name, details)
            summary_lines.append(f"- **{_when(cur.when)}** — text changed (line diff below)")
        else:
            details += [
                f"Binary format ({kind}): no line-by-line comparison. Size "
                f"{prev.size or 0:,} → {cur.size:,} bytes; see the hashes under Versions.",
                "",
            ]
            summary_lines.append(f"- **{_when(cur.when)}** — binary content changed")

    out += ["## Summary", ""] + summary_lines + [""]
    if old_total:
        out += [
            f"> [!WARNING]\n> {old_total:,} record(s) dated more than a year before the change "
            f"were removed or edited (dates from `{_code(date_col or '')}`). "
            "Look at the sections marked ⚠.",
            "",
        ]

    out += ["## Versions", ""]
    vrows = []
    for n, (v, blob, t) in enumerate(zip(found, blobs, tables, strict=True), start=1):
        vrows.append(
            [
                str(n),
                _when(v.when),
                v.kind,
                "—" if v.size is None else f"{v.size:,}",
                "—" if v.size is None else hashlib.sha256(blob).hexdigest()[:16],
                "—" if t is None else f"{len(t.rows):,}",
                f"`{v.commit[:10]}`",
            ]
        )
    out += _table(["#", "recorded", "kind", "bytes", "sha-256 (start)", "rows", "commit"], vrows)
    out += [
        "",
        "Version 1 is dated when the file was first saved; later versions when they were "
        "downloaded again.",
        "",
    ]
    out += details

    repo, key = history.repo_dir(), history.key(path)
    out += [
        "## Method",
        "",
        "- inJester keeps every version of a file it downloads more than once in a local git "
        "repository. Nothing in it is sent anywhere.",
        f"- Rows older than {OLD_RECORD.days} days before a change are flagged by their date "
        + (
            f"column (`{_code(date_col)}`, read as {_readable(date_fmt)})."
            if date_col
            else "column (none was found in this file)."
        ),
        "- Numbers are compared as numbers: the difference column shows the change and its "
        "percentage.",
        "",
        "Look at the versions yourself:",
        "",
        "```sh",
        f'git --git-dir "{repo}" log --stat -- "{key}"',
        f'git --git-dir "{repo}" show {found[0].commit[:10]}:"{key}" > version-1{path.suffix}',
        f'git --git-dir "{repo}" diff {found[-2].commit[:10]} {latest.commit[:10]} -- "{key}"',
        "```",
        "",
    ]
    stamp = now.astimezone().strftime("%Y%m%d-%H%M%S")
    target = cwd / f"injester-changes_{safe_part(path.stem)}_{stamp}.md"
    target.write_text("\n".join(out), encoding="utf-8")
    return target
