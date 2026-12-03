"""Shared Excel tax-lot parsing helpers."""

from __future__ import annotations

from datetime import date as Date
from datetime import datetime
from decimal import Decimal
from typing import Any


def norm_header(value: object) -> str:
    return str(value or "").strip().lower()


def dec(raw: object) -> Decimal:
    if raw is None or raw == "":
        return Decimal("0")
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, (int, float)):
        return Decimal(str(raw))
    text = str(raw).replace(",", "").replace("$", "").strip()
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    return Decimal(text or "0")


def parse_date_flexible(raw: object) -> Date | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, Date):
        return raw
    if isinstance(raw, datetime):
        return raw.date()
    text = str(raw).strip()
    if not text or text.lower() == "multiple":
        return None
    for fmt in (
        "%Y-%m-%d",
        "%m/%d/%Y",
        "%m/%d/%y",
        "%b %d, %Y",
        "%b %d %Y",
    ):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    if " " in text:
        head = text.split(" ", 1)[0]
        try:
            return datetime.strptime(head, "%Y-%m-%d").date()
        except ValueError:
            pass
    if len(text) == 8 and text.isdigit():
        return datetime.strptime(text, "%Y%m%d").date()
    return None


def header_index(headers: tuple[Any, ...]) -> dict[str, int]:
    return {norm_header(h): i for i, h in enumerate(headers) if h is not None and str(h).strip()}


def row_cell(row: tuple[Any, ...], index: dict[str, int], name: str) -> object:
    key = norm_header(name)
    idx = index.get(key)
    if idx is None or idx >= len(row):
        return None
    return row[idx]