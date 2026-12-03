"""Write extracted holdings and transactions with source page/line."""

from __future__ import annotations

from datetime import date as Date
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from statement_pipeline.models import Holding, Statement, Txn


def _dec(v: Decimal | None) -> str:
    if v is None:
        return ""
    return format(v, "f")


def _sec(row: Holding | Txn) -> str:
    ref = row.security_ref
    if ref is None:
        return ""
    parts = [ref.name or "", ref.ticker or "", ref.isin or "", ref.cusip or ""]
    return " | ".join(p for p in parts if p)


def write_extracted_workbook(path: Path, statement: Statement) -> int:
    wb = Workbook()
    ws_txn = wb.active
    ws_txn.title = "Transactions"
    txn_headers = [
        "Date",
        "Type",
        "Amount",
        "Quantity",
        "Price",
        "Description",
        "Security",
        "Route",
        "Source Page",
        "Source Line",
        "Snippet",
    ]
    ws_txn.append(txn_headers)
    for txn in statement.pages.txns:
        ws_txn.append(
            [
                txn.date.isoformat() if isinstance(txn.date, Date) else str(txn.date),
                txn.type.value,
                _dec(txn.amount),
                _dec(txn.quantity),
                _dec(txn.price),
                txn.description,
                _sec(txn),
                txn.route,
                txn.source_ref.page,
                txn.source_ref.line_index if txn.source_ref.line_index is not None else "",
                (txn.source_ref.snippet or "")[:500],
            ]
        )
    ws_h = wb.create_sheet("Holdings")
    h_headers = [
        "As Of",
        "Security",
        "Quantity",
        "Price",
        "Market Value",
        "Cost Basis",
        "Source Page",
        "Source Line",
        "Snippet",
    ]
    ws_h.append(h_headers)
    for hold in statement.pages.holdings:
        ws_h.append(
            [
                hold.as_of.isoformat(),
                _sec(hold),
                _dec(hold.quantity),
                _dec(hold.price),
                _dec(hold.market_value),
                _dec(hold.cost_basis),
                hold.source_ref.page,
                hold.source_ref.line_index if hold.source_ref.line_index is not None else "",
                (hold.source_ref.snippet or "")[:500],
            ]
        )
    wb.save(path)
    return len(statement.pages.txns) + len(statement.pages.holdings)