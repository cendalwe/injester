"""Integrity scores: how often a source answers with usable data, kept on this machine.

Every run records one outcome for the route it fetched:

  ok       data came back and looks sound
  empty    the source answered with nothing (no rows, 0-byte or blank files)
  corrupt  what came back is garbage (judged by the quick /check rules)
  error    a server error, a timeout, or the host couldn't be reached
  gone     404 Not Found or 410 Gone: the data has moved or been removed

A light ping when a source is added, imported or discovered records ok, error or gone
too, at half weight. Refusals (401, 403, 429, bot checks) and the user's own problems
(a missing key, a missing value) record nothing: they say nothing about the source.

The score is a weighted share of ok outcomes among the last 20, newer ones counting
more; gone counts double, and two gone in a row cap the score at 10%. Nothing is
sent anywhere: the scores live in state_dir()/health.json.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from injester import paths

OUTCOMES = ("ok", "empty", "corrupt", "error", "gone")
KEEP = 20
DECAY = 0.9  # each older outcome counts 10% less than the one after it
RANGES = (
    (90, "reliable", "answered with sound data almost every time"),
    (70, "mostly fine", "an occasional failure or empty answer"),
    (40, "unstable", "fails or returns empty or broken data often"),
    (10, "likely broken", "fails most of the time; check the source's site"),
    (0, "broken", "gone (404/410) or never worked lately"),
)


def file() -> Path:
    return paths.state_dir() / "health.json"


def key(item: Any) -> str:
    """What a score belongs to: the thing fetched, not the code, so the same URL keeps its
    score in the catalog, in your sources and in a pack."""
    src, route = item.source, item.route
    kind = item.kind
    if kind in ("kaggle", "huggingface"):
        return f"{kind}:{(route.dataset or '').lower()}"
    if kind == "openbb":
        return f"openbb:{route.command or ''}"
    return src.url_template(route)


def _load() -> dict[str, list[list[Any]]]:
    try:
        data = json.loads(file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get("entries") if isinstance(data, dict) else None
    return entries if isinstance(entries, dict) else {}


def _save(entries: dict[str, list[list[Any]]]) -> None:
    f = file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f".{f.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"version": 1, "entries": entries}), encoding="utf-8")
    os.replace(tmp, f)


def record(k: str, outcome: str, ping: bool = False, now: float | None = None) -> None:
    """Add one outcome. Never raises: a score is never worth a failed download."""
    if outcome not in OUTCOMES or not k:
        return
    try:
        entries = _load()
        row = [round(now or time.time()), outcome] + (["ping"] if ping else [])
        entries[k] = (entries.get(k, []) + [row])[-KEEP:]
        _save(entries)
    except OSError:
        pass


@dataclass(frozen=True)
class Score:
    percent: int
    outcomes: list[list[Any]]

    @property
    def label(self) -> str:
        return describe(self.percent)[0]


def score_of(history: list[list[Any]]) -> Score | None:
    if not history:
        return None
    total = good = 0.0
    weight = 1.0
    for row in reversed(history):
        outcome = row[1] if len(row) > 1 else ""
        w = weight * (0.5 if "ping" in row[2:] else 1.0) * (2.0 if outcome == "gone" else 1.0)
        total += w
        good += w if outcome == "ok" else 0.0
        weight *= DECAY
    percent = round(100 * good / total) if total else 0
    last = [r[1] for r in history[-2:] if len(r) > 1]
    if last == ["gone", "gone"]:
        percent = min(percent, 10)
    return Score(percent, history)


def scores() -> dict[str, Score]:
    out = {}
    for k, history in _load().items():
        s = score_of(history)
        if s is not None:
            out[k] = s
    return out


def score(k: str) -> Score | None:
    return score_of(_load().get(k, []))


def describe(percent: int) -> tuple[str, str]:
    for floor, name, text in RANGES:
        if percent >= floor:
            return name, text
    return RANGES[-1][1], RANGES[-1][2]


def shown(s: Score | None) -> str:
    """For tables: '93%' or '—' when nothing is known yet."""
    return "—" if s is None else f"{s.percent}%"


def style(s: Score | None) -> str:
    if s is None:
        return "dim"
    return (
        "green"
        if s.percent >= 90
        else "default"
        if s.percent >= 70
        else ("yellow" if s.percent >= 40 else "red")
    )


# ---- classifying a failure ------------------------------------------------------------


def outcome_of_error(exc: BaseException) -> str | None:
    """ok/empty/... for a failed run, or None when it says nothing about the source."""
    from injester.net import Blocked

    if isinstance(exc, Blocked):
        return None  # the site works; it refused this fetch level
    status = getattr(exc, "status", None)
    if isinstance(status, int):
        return _status_outcome(status)
    text = str(exc).lower()
    import re

    m = re.match(r"^(\d{3})\b", text)
    if m:
        return _status_outcome(int(m.group(1)))
    if "rate-limiting" in text or "missing value" in text or "key" in text and "env" in text:
        return None
    if text.startswith("request failed") or "too many redirects" in text or "timed out" in text:
        return "error"
    if "didn't answer with json" in text or "no table" in text or "not a zip" in text:
        return "corrupt"
    if "no rows" in text or "nothing" in text and "answered" in text:
        return "empty"
    return None


def _status_outcome(status: int) -> str | None:
    if status in (404, 410):
        return "gone"
    if status >= 500:
        return "error"
    return None  # 401, 403, 429 and the like: a refusal, not a broken source


def outcome_of_files(files: list[Path]) -> str:
    """ok, empty or corrupt for what a run saved, by the quick /check rules."""
    from injester.check import check

    real = [f for f in files if f.is_file()]
    if not real:
        return "empty"
    worst = "ok"
    for f in real:
        r = check(f, deep=False)
        if r.size == 0 or any("holds nothing but" in x.text for x in r.findings):
            worst = "empty" if worst == "ok" else worst
        elif r.rank == 2:
            return "corrupt"
    return worst


# ---- a light ping -------------------------------------------------------------------


def ping_url(url: str, timeout: float = 8.0) -> str | None:
    """ok, error or gone for one URL, or None for a refusal."""
    return head_or_get(url, timeout)


def head_or_get(url: str, timeout: float = 8.0) -> str | None:
    """HEAD, falling back to a 1-byte GET for servers that don't answer HEAD."""
    import httpx

    from injester.sources.common import USER_AGENT

    headers = {"User-Agent": USER_AGENT}
    try:
        with httpx.Client(headers=headers, follow_redirects=True, timeout=timeout) as c:
            r = c.head(url)
            if r.status_code >= 400 and r.status_code not in (404, 410):
                r = c.get(url, headers={"Range": "bytes=0-0"})
                r.close()
    except httpx.HTTPError:
        return "error"
    if r.status_code < 400:
        return "ok"
    return _status_outcome(r.status_code)


def pingable(item: Any) -> str | None:
    """The URL to ping for a route, or None when it can't be known without the user's
    values (a {placeholder} with no single default)."""
    from injester import iterate
    from injester.sources.common import SourceError, fill_url

    if item.kind == "kaggle":
        ds = (item.route.dataset or "").strip("/")
        return f"https://www.kaggle.com/api/v1/datasets/list/{ds}" if ds else None
    if item.kind == "huggingface":
        ds = (item.route.dataset or "").strip("/")
        return f"https://huggingface.co/api/datasets/{ds}" if ds else None
    if item.kind in ("torrent", "browser", "openbb"):
        return None
    values: dict[str, Any] = {}
    for name, value in (item.route.params or {}).items():
        try:
            options = iterate.parse_values(value)
        except iterate.IterateError:
            return None
        if options:
            values[name] = options[0]
    try:
        url, _ = fill_url(item.source.url_template(item.route), values)
    except SourceError:
        return None
    return url


def ping(items: list[Any], workers: int = 8) -> dict[str, str | None]:
    """Ping each route once (several at a time) and record the outcomes at half weight.
    Returns key -> outcome (None: not pinged or refused)."""
    from concurrent.futures import ThreadPoolExecutor

    todo: dict[str, str] = {}
    out: dict[str, str | None] = {}
    for item in items:
        k = key(item)
        url = pingable(item)
        if url is None:
            out[k] = None
        else:
            todo.setdefault(k, url)
    if todo:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = dict(zip(todo, pool.map(ping_url, todo.values()), strict=True))
        for k, outcome in results.items():
            out[k] = outcome
            if outcome:
                record(k, outcome, ping=True)
    return out
