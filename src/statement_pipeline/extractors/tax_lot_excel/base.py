"""Base class for custodian tax-lot Excel readers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import ClassVar

from openpyxl import Workbook

from statement_pipeline.extractors.tax_lot_excel.common import header_index
from statement_pipeline.extractors.tax_lot_excel.types import HeaderMatch, TaxLotParseResult


class TaxLotExcelReader(ABC):
    """One custodian layout: header signature + parse into canonical lots."""

    reader_id: ClassVar[str]
    display_name: ClassVar[str]
    signature_columns: ClassVar[frozenset[str]]

    def header_match(self, wb: Workbook) -> HeaderMatch:
        best_found = 0
        best_missing = self.signature_columns
        for ws in wb.worksheets:
            for row in ws.iter_rows(min_row=1, max_row=35, values_only=True):
                if not row:
                    continue
                idx = set(header_index(row))
                found = self.signature_columns & idx
                missing = self.signature_columns - idx
                if len(found) > best_found:
                    best_found = len(found)
                    best_missing = frozenset(missing)
                if self.signature_columns.issubset(idx) and self._row_matches_signature(row, ws):
                    return HeaderMatch(True, len(self.signature_columns), frozenset())
        full = best_found == len(self.signature_columns)
        return HeaderMatch(full, best_found, best_missing)

    def detect(self, wb: Workbook) -> bool:
        return self.header_match(wb).matched

    @abstractmethod
    def _row_matches_signature(self, header_row: tuple, ws) -> bool:
        """Optional extra checks when signature columns are present (banner row, etc.)."""
        ...

    @abstractmethod
    def parse(self, path: Path, wb: Workbook) -> TaxLotParseResult:
        ...

    def missing_columns_message(self, match: HeaderMatch) -> str:
        return ", ".join(sorted(match.missing_columns))