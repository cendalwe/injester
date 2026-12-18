"""inJester's bridge to OpenBB.

It runs inside OpenBB's own environment, started by inJester as a separate program
(`<openbb python> -I runner.py`), and never imports inJester: the two only exchange JSON.

Request on stdin:
  {"action": "commands", "out": "<file>"}
  {"action": "run", "command": "fred.economy.fred_series", "params": {...}, "keys": {...},
   "out": "<file>"}
Answer, written to "out":
  {"commands": {"fred.economy.fred_series": ["fred"], ...}}
  {"rows": [...], "warnings": [...]}
  {"error": "..."}
"""

from __future__ import annotations

import json
import os
import re
import sys

# One part of a command: lowercase letters, digits and _, never a leading _ (no Python
# internals like __class__). handle() also requires a command OpenBB lists as one.
NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def valid(command: str) -> bool:
    parts = command.split(".")
    return len(parts) >= 2 and all(NAME.match(p) for p in parts)


def _credentials(obb, keys: dict) -> None:
    """Hand OpenBB the keys that match its own credential fields (FRED_API_KEY ->
    fred_api_key); any other value is dropped here."""
    creds = obb.user.credentials
    for field in creds.model_dump():
        value = keys.get(field.upper()) or os.environ.get(field.upper())
        if value:
            setattr(creds, field, value)


def _plain_dates(column) -> bool:
    """A column of dates without times (written as 2024-01-31, not 2024-01-31T00:00:00)."""
    import datetime as dt

    values = [v for v in column.tolist() if v is not None and v == v]
    return bool(values) and all(
        isinstance(v, dt.date) and not isinstance(v, dt.datetime) for v in values
    )


def _rows(result) -> list:
    try:
        df = result.to_dataframe()
    except Exception:
        df = None
    if df is not None:
        if df.index.name is not None or type(df.index).__name__ != "RangeIndex":
            df = df.reset_index()
        for col in df.columns:
            if _plain_dates(df[col]):
                df[col] = df[col].map(lambda v: v.isoformat() if v is not None else None)
        return json.loads(df.to_json(orient="records", date_format="iso"))
    data = result.results
    items = data if isinstance(data, list) else [data]
    out = []
    for item in items:
        if hasattr(item, "model_dump"):
            item = item.model_dump()
        out.append(item if isinstance(item, dict) else {"value": item})
    return out


def handle(request: dict, obb) -> dict:
    if request.get("action") == "commands":
        cov = dict(obb.coverage.commands)
        return {"commands": {k.lstrip("."): list(v) for k, v in cov.items()}}
    command = str(request.get("command", ""))
    if not valid(command):
        return {
            "error": f"{command!r} isn't an OpenBB command (like federal_reserve.treasury_rates)"
        }
    if "." + command not in dict(obb.coverage.commands):
        # Only OpenBB's data commands: never other functions reachable from obb.
        return {"error": f"OpenBB has no command {command}: /openbb <words> finds one"}
    _credentials(obb, request.get("keys") or {})
    fn = obb
    for part in command.split("."):
        fn = getattr(fn, part, None)
        if fn is None:
            return {"error": f"OpenBB has no command {command}: /openbb <words> finds one"}
    result = fn(**(request.get("params") or {}))
    warnings = [str(getattr(w, "message", w)) for w in (result.warnings or [])]
    return {"rows": _rows(result), "warnings": warnings}


def main() -> int:
    request = json.load(sys.stdin)
    try:
        from openbb import obb

        answer = handle(request, obb)
    except Exception as exc:  # OpenBB's own errors: passed on as text
        answer = {"error": f"{type(exc).__name__}: {str(exc).strip()}"}
    with open(request["out"], "w", encoding="utf-8") as f:
        json.dump(answer, f, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
