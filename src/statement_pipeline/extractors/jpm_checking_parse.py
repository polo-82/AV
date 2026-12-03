"""Parsing helpers for JPM checking PDF text."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date as Date
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class JpmTxnRow:
    section: str
    date: Date
    description: str
    amount: Decimal
    page: int
    line_index: int
    raw_line: str


@dataclass
class JpmParsedStatement:
    opening_balance: Decimal | None
    closing_balance: Decimal | None
    transactions: list[JpmTxnRow]


OPENING_RE = re.compile(r"Beginning Balance\s+([\d,]+\.\d{2})")
CLOSING_RE = re.compile(r"Ending Balance\s+\d+\s+\$?([\d,]+\.\d{2})")
LINE_RE = re.compile(r"^(\d{2}/\d{2})\s+(.+?)\s+([\($]*[\d,]+\.\d{2}\)?)\s*$")


def _money(raw: str) -> Decimal:
    stripped = raw.strip().replace("$", "").replace(",", "")
    negative = stripped.startswith("(") and stripped.endswith(")")
    stripped = stripped.strip("()")
    try:
        value = Decimal(stripped)
    except InvalidOperation as exc:
        msg = f"cannot parse money '{raw}'"
        raise ValueError(msg) from exc
    return -value if negative else value


def _parse_md(text: str, *, year: int) -> Date:
    month_s, day_s = text.split("/")
    return Date(year, int(month_s), int(day_s))


_SECTION_TOTALS = {
    "deposits": "Total Deposits & Credits",
    "atm": "Total ATM & Debit Card Transactions",
    "payments": "Total Payments & Transfers",
}


def _parse_section(blob: str, *, page_no: int, year: int, section: str) -> list[JpmTxnRow]:
    rows: list[JpmTxnRow] = []
    active = False
    total_marker = _SECTION_TOTALS[section]
    for line_index, raw_line in enumerate(blob.splitlines(), start=1):
        line = raw_line.strip()
        if section == "deposits" and line.startswith("Deposits & Credits"):
            active = True
            continue
        if section == "atm" and line.startswith("ATM & Debit Card Transactions"):
            active = True
            continue
        if section == "payments" and line.startswith("Payments & Transfers"):
            active = True
            continue
        if not active:
            continue
        if line.startswith(total_marker):
            active = False
            continue
        if line.startswith("Date "):
            continue
        if not line or line.startswith("Daily Ending Balance"):
            continue
        if re.match(r"^\d{2}/\d{2}\s+[\d,]+\.\d{2}\s+\d{2}/\d{2}", line):
            continue
        m = LINE_RE.match(line)
        if m:
            rows.append(
                JpmTxnRow(
                    section=section,
                    date=_parse_md(m.group(1), year=year),
                    description=m.group(2).strip(),
                    amount=abs(_money(m.group(3))),
                    page=page_no,
                    line_index=line_index,
                    raw_line=line,
                )
            )
            continue
        if rows and line and not line.startswith("Daily Ending Balance"):
            if line.startswith(total_marker) or line.startswith("Total "):
                continue
            last = rows[-1]
            rows[-1] = replace(
                last,
                description=f"{last.description}\n{line.strip()}",
                raw_line=f"{last.raw_line}\n{line.strip()}",
            )
    return rows


def parse_jpm_checking_pages(pages: list[str]) -> JpmParsedStatement:
    opening: Decimal | None = None
    closing: Decimal | None = None
    year = 2000
    rows: list[JpmTxnRow] = []
    if pages:
        first = pages[0]
        m = re.search(r"For the Period\s+(\d{1,2}/\d{1,2}/\d{2,4})", first)
        if m:
            period = m.group(1)
            bits = period.split("/")
            y = int(bits[2])
            year = y + 2000 if y < 100 else y
        if mo := OPENING_RE.search(first):
            opening = _money(mo.group(1))
        if mc := CLOSING_RE.search(first):
            closing = _money(mc.group(1))
    for page_no, blob in enumerate(pages, start=1):
        for section in ("deposits", "atm", "payments"):
            rows.extend(_parse_section(blob, page_no=page_no, year=year, section=section))

    deduped = _drop_cross_section_duplicates(rows)
    return JpmParsedStatement(
        opening_balance=opening,
        closing_balance=closing,
        transactions=deduped,
    )


def _drop_cross_section_duplicates(rows: list[JpmTxnRow]) -> list[JpmTxnRow]:
    """Drop the same economic line parsed from both Deposits and ATM; keep same-section repeats."""
    from collections import defaultdict

    by_key: dict[tuple[Date, Decimal, str], list[JpmTxnRow]] = defaultdict(list)
    for row in rows:
        by_key[(row.date, row.amount, row.description)].append(row)
    out: list[JpmTxnRow] = []
    pref_order = ("deposits", "atm", "payments")
    for group in by_key.values():
        sections = {r.section for r in group}
        if len(sections) <= 1:
            out.extend(group)
            continue
        for section in pref_order:
            hits = [r for r in group if r.section == section]
            if hits:
                out.extend(hits)
                break
        else:
            out.extend(group)
    out.sort(key=lambda r: (r.date, r.page, r.line_index, r.section))
    return out