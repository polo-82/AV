"""Date parsing helpers for golden row diff."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any


def parse_row_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_config_date(text: str) -> date:
    return datetime.strptime(text.strip(), "%Y-%m-%d").date()


def month_label_start(month_label: str) -> date:
    """Parse ``Jan-2026`` → first day of month."""
    return datetime.strptime(f"1-{month_label}", "%d-%b-%Y").date()


def last_weekday_on_or_before(d: date) -> date:
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def business_days_apart(left: date, right: date) -> int:
    """Absolute count of weekdays strictly between the two dates (max of path lengths)."""
    if left > right:
        left, right = right, left
    cur = left
    count = 0
    while cur < right:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            count += 1
    return count