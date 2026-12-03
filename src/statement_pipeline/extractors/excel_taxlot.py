"""Entry point for tax-lot Excel upload (custodian reader registry)."""

from __future__ import annotations

from pathlib import Path

from statement_pipeline.extractors.tax_lot_excel import extract_excel_taxlot_statement as _extract
from statement_pipeline.models import Statement


def extract_excel_taxlot_statement(path: Path) -> Statement:
    return _extract(path)