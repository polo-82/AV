"""Custodian tax-lot Excel: reader registry + shared Statement build."""

from __future__ import annotations

from pathlib import Path

from statement_pipeline.extractors.tax_lot_excel.registry import parse_tax_lot_workbook
from statement_pipeline.extractors.tax_lot_excel.statement import statement_from_parse
from statement_pipeline.models import Statement


def extract_excel_taxlot_statement(path: Path) -> Statement:
    parsed = parse_tax_lot_workbook(path)
    return statement_from_parse(path, parsed)