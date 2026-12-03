"""Row-level diff for AV export golden tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any


@dataclass(frozen=True)
class RowDiffResult:
    matched: int
    missing: list[dict[str, Any]]
    extra: list[dict[str, Any]]
    column_mismatches: list[str]


def _norm_cell(value: Any) -> Any:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.strftime("%d-%b-%Y").lstrip("0").replace(" 0", " ")
    if isinstance(value, (int, float)):
        try:
            return Decimal(str(value)).quantize(Decimal("0.01"))
        except InvalidOperation:
            return str(value)
    if isinstance(value, str):
        text = value.strip()
        for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt).date().strftime("%d-%b-%Y").lstrip("0")
            except ValueError:
                continue
        try:
            return Decimal(text.replace(",", "")).quantize(Decimal("0.01"))
        except InvalidOperation:
            return text
    if isinstance(value, Decimal):
        return value.quantize(Decimal("0.01"))
    return value


def _row_key(
    row: dict[str, Any],
    *,
    account_col: str,
    date_col: str,
    amount_col: str,
    type_col: str,
) -> tuple[Any, ...]:
    return (
        _norm_cell(row.get(date_col)),
        str(row.get(account_col, "")).strip(),
        _norm_cell(row.get(amount_col)),
        str(row.get(type_col, "")).strip(),
    )


def compare_rows(
    expected: list[dict[str, Any]],
    actual: list[dict[str, Any]],
    *,
    account_col: str,
    date_col: str,
    amount_col: str,
    type_col: str,
    compare_columns: list[str] | None = None,
    ignore_columns: set[str] | None = None,
) -> RowDiffResult:
    ignore = ignore_columns or set()
    actual_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in actual:
        key = _row_key(row, account_col=account_col, date_col=date_col, amount_col=amount_col, type_col=type_col)
        actual_by_key[key] = row

    missing: list[dict[str, Any]] = []
    matched = 0
    mismatches: list[str] = []
    used_keys: set[tuple[Any, ...]] = set()

    for exp in expected:
        key = _row_key(exp, account_col=account_col, date_col=date_col, amount_col=amount_col, type_col=type_col)
        act = actual_by_key.get(key)
        if act is None:
            missing.append(exp)
            continue
        used_keys.add(key)
        matched += 1
        for col, exp_val in exp.items():
            if col in ignore:
                continue
            if compare_columns is not None and col not in compare_columns:
                continue
            if col not in act:
                continue
            ev = _norm_cell(exp_val)
            av = _norm_cell(act.get(col))
            if ev == av:
                continue
            mismatches.append(f"{key} column {col}: expected {ev!r} got {av!r}")

    extra = [
        row
        for row in actual
        if _row_key(row, account_col=account_col, date_col=date_col, amount_col=amount_col, type_col=type_col)
        not in used_keys
    ]
    return RowDiffResult(matched=matched, missing=missing, extra=extra, column_mismatches=mismatches)