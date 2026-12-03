"""Holdings-style tax-lot grid (sample A)."""

from __future__ import annotations

import re
from datetime import date as Date
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from statement_pipeline.extractors.tax_lot_excel.base import TaxLotExcelReader
from statement_pipeline.extractors.tax_lot_excel.common import (
    dec,
    header_index,
    parse_date_flexible,
    row_cell,
)
from statement_pipeline.extractors.tax_lot_excel.types import TaxLotParseResult
from statement_pipeline.models import ReportedTotals
from statement_pipeline.tax_lot_detail import TaxLotDetail

_SIGNATURE = frozenset(
    {
        "description",
        "account number",
        "symbol",
        "quantity",
        "market value (issue)",
        "original cost (issue)",
        "latest price (issue)",
        "unrealized gain/loss (issue)",
    }
)
_FOOTER_START = re.compile(r"^(important|disclaimer|please note)", re.I)
_SPLIT_RATIO = Decimal("2")


def _position_cost_from_gl(market_value: Decimal, unreal_gl: Decimal) -> Decimal:
    """Current-lot cost basis: MV − unrealized G/L (matches custodian grid)."""
    return (market_value - unreal_gl).quantize(Decimal("0.01"))


def _holdings_grid_notes(
    *,
    orig_qty: Decimal,
    orig_cost: Decimal,
    quantity: Decimal,
    tail: str,
) -> str:
    parts: list[str] = []
    if orig_qty != quantity:
        parts.append(f"orig_qty={orig_qty} orig_cost={orig_cost}")
    if tail:
        parts.append(tail)
    return "; ".join(parts)


class HoldingsGridReader(TaxLotExcelReader):
    reader_id = "holdings_grid"
    display_name = "Holdings grid (Description / Account Number / Symbol)"
    signature_columns = _SIGNATURE

    def _row_matches_signature(self, _header_row: tuple, _ws) -> bool:
        return True

    def _header_row(self, ws) -> int:
        for row_no, row in enumerate(ws.iter_rows(min_row=1, max_row=30, values_only=True), 1):
            if row and _SIGNATURE.issubset(header_index(row)):
                return row_no
        msg = f"{self.reader_id}: header row not found"
        raise ValueError(msg)

    def _parse_banner(self, ws, header_row: int) -> tuple[Date | None, str]:
        as_of: Date | None = None
        account_name = ""
        for row in ws.iter_rows(min_row=1, max_row=header_row - 1, values_only=True):
            if not row or not row[0]:
                continue
            label = str(row[0]).strip().lower()
            val = row[1] if len(row) > 1 else ""
            if label == "account name" and val:
                account_name = str(val).strip()
            if label == "report timeframe" and val:
                m = re.search(r"(\w+\s+\d{1,2},\s+\d{4})", str(val))
                if m:
                    as_of = parse_date_flexible(m.group(1))
        return as_of, account_name

    def parse(self, path: Path, wb: Workbook) -> TaxLotParseResult:
        ws = wb.worksheets[0]
        header_row = self._header_row(ws)
        as_of, banner_acct = self._parse_banner(ws, header_row)
        headers = next(ws.iter_rows(min_row=header_row, max_row=header_row, values_only=True))
        idx = header_index(headers)
        lots: list[TaxLotDetail] = []
        for row_no, row in enumerate(
            ws.iter_rows(min_row=header_row + 1, values_only=True),
            header_row + 1,
        ):
            if not row or not row[0]:
                continue
            desc = str(row[0]).strip()
            if _FOOTER_START.match(desc):
                break
            if desc.lower() == "holdings":
                continue
            qty = dec(row_cell(row, idx, "Quantity"))
            sym = str(row_cell(row, idx, "Symbol") or "").strip()
            if qty == 0 and not sym:
                continue
            orig_qty = dec(row_cell(row, idx, "Original Quantity"))
            orig_cost = dec(row_cell(row, idx, "Original Cost (Issue)"))
            mv = dec(row_cell(row, idx, "Market Value (Issue)"))
            ugl = dec(row_cell(row, idx, "Unrealized Gain/Loss (Issue)"))
            unit_cost = dec(row_cell(row, idx, "Unit Cost (Issue)"))
            cost_base = _position_cost_from_gl(mv, ugl)
            tail = str(row[-1] or "").strip() if row else ""
            flag = ""
            if orig_qty > 0 and qty > 0 and orig_qty != qty:
                ratio = max(orig_qty / qty, qty / orig_qty)
                if ratio >= _SPLIT_RATIO:
                    flag = "SPLIT_RATIO"
            row_as_of = as_of or Date.today()
            lots.append(
                TaxLotDetail(
                    source_file=path.name,
                    source_row=row_no,
                    account=str(row_cell(row, idx, "Account Number") or "").strip(),
                    sub_acct="",
                    account_name=str(row_cell(row, idx, "Account Name") or "").strip()
                    or banner_acct,
                    as_of_date=row_as_of,
                    security_id=sym or desc[:32],
                    ticker=sym,
                    description=desc,
                    category=str(row_cell(row, idx, "Major Asset Class") or "").strip(),
                    trade_date=parse_date_flexible(row_cell(row, idx, "Trade Date")),
                    quantity=qty,
                    cost_base=cost_base,
                    market_value_base=mv,
                    market_value_local=mv,
                    price_base=dec(row_cell(row, idx, "Latest Price (Issue)")),
                    unit_cost_base=unit_cost,
                    unreal_gl_total_base=ugl,
                    f48_qty_like=orig_qty,
                    alt_cost_f53_base=orig_cost,
                    f49_uc=str(row_cell(row, idx, "Tax Term") or "").strip(),
                    f45_flag=flag,
                    notes=_holdings_grid_notes(
                        orig_qty=orig_qty,
                        orig_cost=orig_cost,
                        quantity=qty,
                        tail=tail,
                    ),
                )
            )
        if not lots:
            msg = f"{self.reader_id}: no lot rows after header"
            raise ValueError(msg)
        accounts = sorted({lot.account for lot in lots if lot.account})
        account_ref = accounts[0] if len(accounts) == 1 else "MULTI"
        as_of = as_of or Date.today()
        return TaxLotParseResult(
            reader_id=self.reader_id,
            institution="Custodian Excel Holdings",
            as_of=as_of,
            account_ref=account_ref,
            currency="USD",
            lots=lots,
            reported_totals=ReportedTotals(
                excel_format=self.reader_id,
                row_counts={"excel_lot_rows": len(lots)},
            ),
        )