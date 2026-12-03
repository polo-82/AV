"""Cell-level xlsx comparison with exact Decimal semantics."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl.worksheet.worksheet import Worksheet


@dataclass(frozen=True)
class CellMismatch:
    row: int
    column: str
    expected: object
    actual: object
    reason: str


def _norm(value: object) -> object:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return str(value).strip()


def _exact_override(
    overrides: dict[str, str],
    sheet: str,
    row: int,
    col_index: int,
) -> Decimal | None:
    from openpyxl.utils import get_column_letter

    key = f"{sheet}!{get_column_letter(col_index)}{row}"
    if key in overrides:
        return Decimal(overrides[key])
    return None


def compare_sheet(
    expected_ws: Worksheet,
    actual_ws: Worksheet,
    *,
    exact_overrides: dict[str, str] | None = None,
) -> tuple[int, int, list[CellMismatch]]:
    overrides = exact_overrides or {}
    headers = [expected_ws.cell(1, c).value for c in range(1, expected_ws.max_column + 1)]
    row_count = expected_ws.max_row - 1
    cell_count = row_count * len(headers)
    mismatches: list[CellMismatch] = []

    for row in range(2, expected_ws.max_row + 1):
        for col_index, header in enumerate(headers, start=1):
            expected_raw = expected_ws.cell(row, col_index).value
            actual_raw = actual_ws.cell(row, col_index).value
            override = _exact_override(overrides, expected_ws.title, row, col_index)
            if override is not None:
                expected_val: object = override
            else:
                expected_val = _norm(expected_raw)
            actual_val = _norm(actual_raw)
            if expected_val == actual_val:
                continue
            mismatches.append(
                CellMismatch(
                    row=row,
                    column=str(header),
                    expected=expected_val,
                    actual=actual_val,
                    reason="value differs",
                )
            )
    return row_count, cell_count - len(mismatches), mismatches


def load_exact_overrides(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        msg = "exact override file must be a JSON object"
        raise ValueError(msg)
    return {str(k): str(v) for k, v in data.items()}