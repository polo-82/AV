"""Minimal in-repo test fixture (Tax Lots + Source Totals sheet)."""

from __future__ import annotations

from datetime import date as Date
from pathlib import Path

from openpyxl import Workbook

from statement_pipeline.extractors.tax_lot_excel.base import TaxLotExcelReader
from statement_pipeline.extractors.tax_lot_excel.common import (
    dec,
    header_index,
    norm_header,
    parse_date_flexible,
    row_cell,
)
from statement_pipeline.extractors.tax_lot_excel.types import TaxLotParseResult
from statement_pipeline.models import ReportedTotals
from statement_pipeline.tax_lot_detail import TaxLotDetail

_SIGNATURE = frozenset(
    {
        "account",
        "as-of date",
        "security id",
        "quantity",
        "cost (base)",
        "market value (base)",
    }
)


class MinimalFixtureReader(TaxLotExcelReader):
    reader_id = "minimal_fixture"
    display_name = "Minimal test fixture (Tax Lots sheet)"
    signature_columns = _SIGNATURE

    def _row_matches_signature(self, _header_row: tuple, _ws) -> bool:
        return True

    def detect(self, wb: Workbook) -> bool:
        if "Tax Lots" not in wb.sheetnames:
            return False
        ws = wb["Tax Lots"]
        headers = next(ws.iter_rows(min_row=1, max_row=1, values_only=True))
        return _SIGNATURE.issubset(set(header_index(headers)))

    def header_match(self, wb: Workbook):
        from statement_pipeline.extractors.tax_lot_excel.types import HeaderMatch

        if not self.detect(wb):
            idx: set[str] = set()
            if "Tax Lots" in wb.sheetnames:
                row = next(wb["Tax Lots"].iter_rows(min_row=1, max_row=1, values_only=True))
                idx = set(header_index(row))
            missing = self.signature_columns - idx
            return HeaderMatch(False, len(idx & self.signature_columns), frozenset(missing))
        return HeaderMatch(True, len(self.signature_columns), frozenset())

    def parse(self, path: Path, wb: Workbook) -> TaxLotParseResult:
        ws = wb["Tax Lots"]
        rows = list(ws.iter_rows(values_only=True))
        index = header_index(rows[0])
        lots: list[TaxLotDetail] = []
        as_of: Date | None = None
        for row_no, row in enumerate(rows[1:], start=2):
            if not row or all(c is None or str(c).strip() == "" for c in row):
                continue
            row_as_of = parse_date_flexible(row_cell(row, index, "as-of date"))
            if row_as_of is None:
                msg = f"row {row_no}: missing as-of date"
                raise ValueError(msg)
            as_of = as_of or row_as_of
            mvb = dec(row_cell(row, index, "market value (base)"))
            lots.append(
                TaxLotDetail(
                    source_file=path.name,
                    source_row=row_no,
                    account=str(row_cell(row, index, "account") or "").strip(),
                    sub_acct="",
                    account_name="",
                    as_of_date=row_as_of,
                    security_id=str(row_cell(row, index, "security id") or "").strip(),
                    isin=str(row_cell(row, index, "isin") or "").strip(),
                    ticker=str(row_cell(row, index, "ticker") or "").strip(),
                    description=str(row_cell(row, index, "description") or "").strip(),
                    trade_date=parse_date_flexible(row_cell(row, index, "trade date")),
                    quantity=dec(row_cell(row, index, "quantity")),
                    cost_base=dec(row_cell(row, index, "cost (base)")),
                    market_value_base=mvb,
                    market_value_local=mvb,
                )
            )
        reported = None
        if "Source Totals" in wb.sheetnames:
            for row in wb["Source Totals"].iter_rows(min_row=1, max_row=20, values_only=True):
                if row and row[0] and "reported" in norm_header(row[0]):
                    reported = dec(row[1])
        as_of = as_of or Date.today()
        return TaxLotParseResult(
            reader_id=self.reader_id,
            institution="Custodian Excel",
            as_of=as_of,
            account_ref="FIXTURE",
            currency="USD",
            lots=lots,
            reported_totals=ReportedTotals(
                excel_format=self.reader_id,
                total_market_value=reported,
                row_counts={"excel_lot_rows": len(lots)},
            ),
        )