"""Parameters that run over several values: ranges, lists and "ask me".

    "?"                          ask every run (answer with a value, a range or a list)
    "2021..2026"                 every integer, both ends included; "2020..2026/2" steps by 2
    "2024-01..2024-06"           months (also "202401..202406")
    "2024-01-01..2024-01-31"     days
    "[2021,2023,2025]"           a list (or a TOML array)
    anything else                one literal value: plain commas stay literal

Several iterated params make every combination; a route's `each = [{...}, {...}]`
runs exact pairs of values.
"""

from __future__ import annotations

import itertools
import re
from datetime import date, timedelta
from typing import Any

ASK = "?"
MAX_VALUES = 1000

_RANGE = re.compile(r"\s*([0-9][0-9-]*)\s*\.\.\s*([0-9][0-9-]*)\s*(?:/\s*(\d+))?\s*")
_INT = re.compile(r"\d+")
_MONTH = re.compile(r"(\d{4})-(\d{2})")
_MONTH6 = re.compile(r"(\d{4})(\d{2})")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")

ALIKE = "both ends must look alike, like 2021..2026, 2024-01..2024-06 or 2024-01-01..2024-01-31"


class IterateError(ValueError):
    """A range or list that can't be used; the message says why."""


def _months(y1: int, m1: int, y2: int, m2: int, step: int, fmt: str) -> list[str]:
    a, b = y1 * 12 + m1 - 1, y2 * 12 + m2 - 1
    _check(a, b, step)
    return [fmt.format(y=n // 12, m=n % 12 + 1) for n in range(a, b + 1, step)]


def _check(a: int, b: int, step: int) -> None:
    if b < a:
        raise IterateError("the range ends before it starts")
    if (b - a) // step + 1 > MAX_VALUES:
        raise IterateError(f"that's over {MAX_VALUES} values; narrow it or split it")


def _range(text: str) -> list[str] | None:
    m = _RANGE.fullmatch(text)
    if not m:
        loose = re.fullmatch(r"\s*(\d[\w-]*)\s*\.\.\s*(\S*)\s*", text)
        if loose:  # starts like a range but the end isn't one: say so
            raise IterateError(f"{text}: {ALIKE}")
        return None
    a, b, step = m.group(1), m.group(2), int(m.group(3) or 1)
    if step < 1:
        raise IterateError("the step must be 1 or more")
    if _DAY.fullmatch(a) and _DAY.fullmatch(b):
        try:
            d1, d2 = date.fromisoformat(a), date.fromisoformat(b)
        except ValueError as exc:
            raise IterateError(f"{text}: {exc}") from exc
        _check(0, (d2 - d1).days, step)
        return [(d1 + timedelta(days=n)).isoformat() for n in range(0, (d2 - d1).days + 1, step)]
    ma, mb = _MONTH.fullmatch(a), _MONTH.fullmatch(b)
    if ma and mb:
        y1, m1, y2, m2 = (int(x) for x in (*ma.groups(), *mb.groups()))
        if not (1 <= m1 <= 12 and 1 <= m2 <= 12):
            raise IterateError(f"{text}: months go from 01 to 12")
        return _months(y1, m1, y2, m2, step, "{y:04d}-{m:02d}")
    ma, mb = _MONTH6.fullmatch(a), _MONTH6.fullmatch(b)
    if ma and mb and all(1 <= int(x) <= 12 for x in (ma.group(2), mb.group(2))):
        y1, m1, y2, m2 = (int(x) for x in (*ma.groups(), *mb.groups()))
        return _months(y1, m1, y2, m2, step, "{y:04d}{m:02d}")
    if _INT.fullmatch(a) and _INT.fullmatch(b):
        lo, hi = int(a), int(b)
        _check(lo, hi, step)
        width = len(a) if a.startswith("0") and len(a) > 1 else 0  # keep 001..010 padded
        return [str(n).zfill(width) for n in range(lo, hi + 1, step)]
    raise IterateError(f"{text}: {ALIKE}")


def is_iterated(value: Any) -> bool:
    """True for "?", a range, a [list] or a TOML array."""
    if isinstance(value, (list, tuple)):
        return True
    if not isinstance(value, str):
        return False
    v = value.strip()
    if v == ASK or (v.startswith("[") and v.endswith("]")):
        return True
    try:
        return _range(v) is not None
    except IterateError:
        return True  # it's meant as a range; parse_values reports the problem


def parse_values(value: Any, commas: bool = False) -> list[str]:
    """Every value a parameter stands for. commas=True also splits a,b,c (for answers
    typed at the "ask" prompt, where a comma can only mean a list)."""
    if isinstance(value, (list, tuple)):
        items = [str(x).strip() for x in value]
    else:
        v = str(value).strip()
        if v == ASK:
            raise IterateError("this value is asked when you run it")
        if v.startswith("[") and v.endswith("]"):
            items = [x.strip().strip("'\"") for x in v[1:-1].split(",")]
        else:
            found = _range(v)
            if found is not None:
                return found
            items = [x.strip() for x in v.split(",")] if commas and "," in v else [v]
    items = [x for x in items if x != ""]
    if not items:
        raise IterateError("the list is empty")
    if len(items) > MAX_VALUES:
        raise IterateError(f"that's over {MAX_VALUES} values; narrow it or split it")
    return items


def answer_to_spec(answer: str) -> str:
    """What someone typed at the ask prompt, as a value inJester can store or expand."""
    answer = answer.strip()
    values = parse_values(answer, commas=True)
    if len(values) == 1:
        return values[0]
    if _range(answer) is not None or answer.startswith("["):
        return answer
    return "[" + ",".join(values) + "]"


def combinations(
    params: dict[str, Any], each: list[dict[str, Any]] | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """Every run: one dict of plain values per combination, and the names that vary."""
    expanded: dict[str, list[Any]] = {}
    for k, v in params.items():
        if is_iterated(v):
            try:
                expanded[k] = parse_values(v)
            except IterateError as exc:
                raise IterateError(f"{k}: {exc}") from exc
        else:
            expanded[k] = [v]
    varying = [k for k, vals in expanded.items() if len(vals) > 1]
    runs = [
        dict(zip(expanded, vals, strict=True)) for vals in itertools.product(*expanded.values())
    ]
    if each:
        runs = [{**r, **{k: str(v) for k, v in e.items()}} for r in runs for e in each]
        varying += [k for k in dict.fromkeys(k for e in each for k in e) if k not in varying]
    if len(runs) > MAX_VALUES:
        raise IterateError(f"{len(runs)} combinations is over {MAX_VALUES}; narrow the ranges")
    return runs, varying


def describe(run: dict[str, Any], varying: list[str]) -> str:
    """year=2023, state=CA"""
    return ", ".join(f"{k}={run[k]}" for k in varying)


def label(run: dict[str, Any], varying: list[str]) -> str:
    """year-2023_state-CA, safe in file names."""
    parts = [f"{k}-{run[k]}" for k in varying]
    return re.sub(r"[^\w.-]+", "-", "_".join(parts)).strip("-")[:120]
