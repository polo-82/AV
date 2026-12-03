"""Pershing NetX360 Unrealized Gain/Loss export (sample B)."""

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
        "asset category",
        "security identifier",
        "taxlot id",
        "trade date",
        "market value",
        "gain/loss",
        "current total cost",
        "quantity",
    }
)


def load_pershing_summary_rows(path: Path) -> dict[str, dict[str, Decimal]]:
    """Re-read Multiple (position summary) rows for tie-out checks."""
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True)
    reader = PershingNetxUglReader()
    ws = wb["ExportExcel"] if "ExportExcel" in wb.sheetnames else wb.worksheets[0]
    header_row = reader._header_row(ws)
    headers = next(ws.iter_rows(min_row=header_row, max_row=header_row, values_only=True))
    idx = header_index(headers)
    out: dict[str, dict[str, Decimal]] = {}
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        if not row:
            continue
        if str(row_cell(row, idx, "Trade Date")).strip().lower() != "multiple":
            continue
        sec = str(row_cell(row, idx, "Security Identifier") or "").strip()
        out[sec] = {
            "quantity": dec(row_cell(row, idx, "Quantity")),
            "cost": dec(row_cell(row, idx, "Current Total Cost")),
            "mv": dec(row_cell(row, idx, "Market Value")),
            "gl": dec(row_cell(row, idx, "Gain/Loss")),
        }
    return out


class PershingNetxUglReader(TaxLotExcelReader):
    reader_id = "pershing_netx_ugl"
    display_name = "Pershing NetX360 Unrealized Gain/Loss (ExportExcel)"
    signature_columns = _SIGNATURE

    def _row_matches_signature(self, _header_row: tuple, ws) -> bool:
        for row in ws.iter_rows(min_row=1, max_row=5, values_only=True):
            if row and row[0] and str(row[0]).strip().lower().startswith("unrealized gain loss"):
                return True
        return False

    def _header_row(self, ws) -> int:
        for row_no, row in enumerate(ws.iter_rows(min_row=1, max_row=25, values_only=True), 1):
            if row and _SIGNATURE.issubset(header_index(row)):
                return row_no
        msg = f"{self.reader_id}: header row not found"
        raise ValueError(msg)

    def _banner_decimal(self, label_prefix: str, rows: list[tuple]) -> Decimal | None:
        for row in rows:
            if not row or not row[0]:
                continue
            text = str(row[0]).strip()
            if text.lower().startswith(label_prefix.lower()):
                m = re.search(r"([\d,]+\.\d+|-[\d,]+\.\d+)", text)
                if m:
                    return dec(m.group(1))
        return None

    def _banner_int(self, label_prefix: str, rows: list[tuple]) -> int | None:
        for row in rows:
            if not row or not row[0]:
                continue
            text = str(row[0]).strip()
            if text.lower().startswith(label_prefix.lower()):
                m = re.search(r":\s*(\d+)", text)
                if m:
                    return int(m.group(1))
        return None

    def parse(self, path: Path, wb: Workbook) -> TaxLotParseResult:
        ws = wb["ExportExcel"] if "ExportExcel" in wb.sheetnames else wb.worksheets[0]
        header_row = self._header_row(ws)
        banner_rows = list(ws.iter_rows(min_row=1, max_row=header_row - 1, values_only=True))
        as_of: Date | None = None
        account = ""
        client = ""
        for row in banner_rows:
            if not row or not row[0]:
                continue
            text = str(row[0]).strip()
            if text.lower().startswith("account:"):
                account = text.split(":", 1)[-1].strip()
            if text.lower().startswith("client:"):
                client = text.split(":", 1)[-1].strip()
            if text.lower().startswith("as of:"):
                m = re.search(r"(\w+\s+\d{1,2},\s+\d{4})", text)
                if m:
                    as_of = parse_date_flexible(m.group(1))
        headers = next(ws.iter_rows(min_row=header_row, max_row=header_row, values_only=True))
        idx = header_index(headers)
        lots: list[TaxLotDetail] = []
        summary_count = 0
        for row_no, row in enumerate(
            ws.iter_rows(min_row=header_row + 1, values_only=True),
            header_row + 1,
        ):
            if not row or not any(c is not None and str(c).strip() for c in row):
                continue
            trade_raw = row_cell(row, idx, "Trade Date")
            trade_text = str(trade_raw).strip() if trade_raw is not None else ""
            sec_id = str(row_cell(row, idx, "Security Identifier") or "").strip()
            if trade_text.lower() == "multiple":
                summary_count += 1
                continue
            is_mmf = sec_id.upper() == "MMFNMFD"
            taxlot_id = str(row_cell(row, idx, "Taxlot ID") or "").strip()
            symbol = str(row_cell(row, idx, "Symbol") or row_cell(row, idx, "Cusip") or sec_id)
            trade = parse_date_flexible(trade_raw)
            if is_mmf and trade is None and trade_raw not in (None, ""):
                trade = parse_date_flexible(str(trade_raw))
            term = str(row_cell(row, idx, "Term") or row_cell(row, idx, "Taxlot Category") or "")
            cusip = str(row_cell(row, idx, "Cusip") or "").strip()
            desc = str(row_cell(row, idx, "Security Description") or "").strip()
            category = str(row_cell(row, idx, "Asset Category") or "").strip()
            if category.lower() == "disclaimers":
                continue
            if is_mmf:
                category = "Money Market / Cash"
            if not is_mmf and not taxlot_id and not sec_id:
                continue
            ugl = dec(row_cell(row, idx, "Gain/Loss"))
            lots.append(
                TaxLotDetail(
                    source_file=path.name,
                    source_row=row_no,
                    account=account,
                    sub_acct="",
                    account_name=client,
                    as_of_date=as_of or Date.today(),
                    security_id=sec_id or cusip,
                    sedol=cusip,
                    ticker=symbol.strip(),
                    description=desc or sec_id,
                    category=category,
                    trade_date=trade,
                    quantity=dec(row_cell(row, idx, "Quantity")),
                    cost_base=dec(row_cell(row, idx, "Current Total Cost")),
                    market_value_base=dec(row_cell(row, idx, "Market Value")),
                    market_value_local=dec(row_cell(row, idx, "Market Value")),
                    price_base=dec(row_cell(row, idx, "Last Price")),
                    unit_cost_base=dec(row_cell(row, idx, "Unit Cost")),
                    unreal_gl_total_base=ugl,
                    st_unreal_gl_base=ugl if "SHORT" in term.upper() or not term else Decimal("0"),
                    lt_unreal_gl_base=ugl if "LONG" in term.upper() else Decimal("0"),
                    f49_uc=term,
                    f57_related_id=taxlot_id,
                    notes=taxlot_id,
                    f45_flag="MMF" if is_mmf else "",
                )
            )
        if not lots:
            msg = f"{self.reader_id}: no lot rows (only summaries?)"
            raise ValueError(msg)
        as_of = as_of or Date.today()
        banner_net = self._banner_decimal("Net Unrealized", banner_rows)
        return TaxLotParseResult(
            reader_id=self.reader_id,
            institution="Pershing NetX360",
            as_of=as_of,
            account_ref=account or "UNKNOWN",
            currency="USD",
            lots=lots,
            reported_totals=ReportedTotals(
                excel_format=self.reader_id,
                total_market_value=sum((lot.market_value_base for lot in lots), start=Decimal("0")),
                txn_type_totals={
                    "banner_net_unrealized_gl": banner_net or Decimal("0"),
                    "banner_short_term_gain": self._banner_decimal("Short Term Gain", banner_rows)
                    or Decimal("0"),
                    "banner_short_term_loss": self._banner_decimal("Short Term Loss", banner_rows)
                    or Decimal("0"),
                    "banner_long_term_gain": self._banner_decimal("Long Term Gain", banner_rows)
                    or Decimal("0"),
                    "banner_long_term_loss": self._banner_decimal("Long Term Loss", banner_rows)
                    or Decimal("0"),
                },
                row_counts={
                    "excel_lot_rows": len(lots),
                    "excel_summary_rows": summary_count,
                    "banner_number_of_records": (
                        self._banner_int("Number of records", banner_rows) or 0
                    ),
                    "excel_securities_with_lots": len({lot.security_id for lot in lots}),
                },
            ),
        )