"""Deterministic JPM business checking statement extractor."""

from __future__ import annotations

import re
import uuid
from datetime import date as Date
from decimal import Decimal
from pathlib import Path

from statement_pipeline.clients.models import ClientConfig
from statement_pipeline.extractors.jpm_checking_parse import parse_jpm_checking_pages
from statement_pipeline.extractors.pdf_util import extract_page_texts, sha256_file
from statement_pipeline.models import (
    ReportedTotals,
    SourceRef,
    Statement,
    StatementPages,
    StatementType,
    Txn,
    TxnType,
)

PERIOD_RE = re.compile(
    r"For the Period\s+(\d{1,2}/\d{1,2}/\d{2,4})\s+to\s+(\d{1,2}/\d{1,2}/\d{2,4})",
)


def _parse_mdy(text: str, *, year_hint: int | None = None) -> Date:
    month_s, day_s, year_s = text.split("/")
    month, day = int(month_s), int(day_s)
    year = int(year_s)
    if year < 100:
        year += 2000
    if year_hint is not None and year_hint >= 2000 and year != year_hint:
        year = year_hint
    return Date(year, month, day)


def extract_jpm_checking_statement(
    path: Path,
    *,
    client: ClientConfig,
    account_key: str,
) -> Statement:
    pages = extract_page_texts(path)
    period_start = Date(2000, 1, 1)
    period_end = Date(2000, 1, 31)
    for blob in pages:
        if m := PERIOD_RE.search(blob):
            period_start = _parse_mdy(m.group(1))
            period_end = _parse_mdy(m.group(2), year_hint=period_start.year)

    parsed = parse_jpm_checking_pages(pages)
    txns: list[Txn] = []
    for row in parsed.transactions:
        txn_type = TxnType.DEPOSIT if row.section == "deposits" else TxnType.WITHDRAWAL
        amount = row.amount if txn_type == TxnType.DEPOSIT else -abs(row.amount)
        txns.append(
            Txn(
                date=row.date,
                type=txn_type,
                description=row.description,
                amount=amount,
                currency="USD",
                route="av_bank_cash_ledger",
                source_ref=SourceRef(
                    page=row.page,
                    line_index=row.line_index,
                    snippet=row.raw_line[:200],
                ),
            )
        )

    deposit_total = sum((t.amount for t in txns if t.type == TxnType.DEPOSIT), start=Decimal("0"))
    withdrawal_total = sum(
        (t.amount for t in txns if t.type == TxnType.WITHDRAWAL),
        start=Decimal("0"),
    )
    reported = ReportedTotals(
        opening_balance=parsed.opening_balance,
        closing_balance=parsed.closing_balance,
        txn_type_totals={
            TxnType.DEPOSIT.value: deposit_total,
            TxnType.WITHDRAWAL.value: withdrawal_total,
        },
        row_counts={"txns": len(txns)},
    )

    ctx = client.export_context(account_key)
    return Statement(
        id=str(uuid.uuid4()),
        source_file=path.name,
        source_sha256=sha256_file(path),
        institution="JPMorgan",
        account_ref=ctx.account_number_masked,
        export_context=ctx,
        statement_type=StatementType.BANK,
        period_start=period_start,
        period_end=period_end,
        currency="USD",
        reported_totals=reported,
        pages=StatementPages(txns=txns),
    )