"""File writers. Phase 2: csv and json; parquet, pdf, xml and md arrive in Phase 3."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from injester.export.flatten import columns, flatten_row

FORMATS = ("csv", "json")

# Export settings (editable preferences arrive in Phase 3).
EXPORT_DELIMITER = ","
EXPORT_ENCODING = "utf-8"


def write_csv(
    rows: list[dict[str, Any]],
    path: Path,
    delimiter: str = EXPORT_DELIMITER,
    encoding: str = EXPORT_ENCODING,
):
    flat = [flatten_row(r) for r in rows]
    with path.open("w", newline="", encoding=encoding) as f:
        writer = csv.DictWriter(f, fieldnames=columns(flat), delimiter=delimiter, restval="")
        writer.writeheader()
        for row in flat:
            writer.writerow({k: ("" if v is None else v) for k, v in row.items()})


def write_json(rows: list[dict[str, Any]], path: Path, encoding="utf-8"):
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding=encoding)


def write(rows: list[dict[str, Any]], path: Path, fmt: str) -> None:
    if fmt == "csv":
        write_csv(rows, path)
    elif fmt == "json":
        write_json(rows, path)
    else:
        raise ValueError(f"unsupported format: {fmt} (available now: {', '.join(FORMATS)})")
