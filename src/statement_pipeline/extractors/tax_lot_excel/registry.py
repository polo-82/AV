"""Select custodian reader by header signature."""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from statement_pipeline.extractors.tax_lot_excel.base import TaxLotExcelReader
from statement_pipeline.extractors.tax_lot_excel.readers import READER_INSTANCES
from statement_pipeline.extractors.tax_lot_excel.types import HeaderMatch, TaxLotParseResult


def _closest_reader(wb) -> tuple[TaxLotExcelReader, HeaderMatch]:
    best_reader = READER_INSTANCES[0]
    best_match = best_reader.header_match(wb)
    for reader in READER_INSTANCES[1:]:
        match = reader.header_match(wb)
        if match.columns_found > best_match.columns_found:
            best_reader = reader
            best_match = match
    return best_reader, best_match


def resolve_reader(wb) -> TaxLotExcelReader:
    for reader in READER_INSTANCES:
        if reader.detect(wb):
            return reader
    closest, match = _closest_reader(wb)
    sheet_names = sorted(ws.title for ws in wb.worksheets)
    msg = (
        f"No tax-lot Excel reader matched (sheets: {sheet_names}). "
        f"Closest layout: {closest.display_name} ({closest.reader_id}); "
        f"missing header columns: {closest.missing_columns_message(match)}"
    )
    raise ValueError(msg)


def parse_tax_lot_workbook(path: Path) -> TaxLotParseResult:
    wb = load_workbook(path, data_only=True)
    reader = resolve_reader(wb)
    return reader.parse(path, wb)