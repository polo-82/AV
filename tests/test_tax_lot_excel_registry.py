"""Tax-lot Excel reader registry."""

from __future__ import annotations

import pytest
from openpyxl import Workbook

from statement_pipeline.extractors.tax_lot_excel.registry import resolve_reader


def test_unknown_layout_names_closest_reader() -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["Description", "Account Number", "Symbol", "Quantity"])
    with pytest.raises(ValueError, match="Closest layout"):
        resolve_reader(wb)
    with pytest.raises(ValueError, match="missing header columns"):
        resolve_reader(wb)