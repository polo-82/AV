"""Types for custodian tax-lot Excel readers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as Date

from statement_pipeline.models import ReportedTotals
from statement_pipeline.tax_lot_detail import TaxLotDetail


@dataclass(frozen=True)
class HeaderMatch:
    matched: bool
    columns_found: int
    missing_columns: frozenset[str]


@dataclass
class TaxLotParseResult:
    reader_id: str
    institution: str
    as_of: Date
    account_ref: str
    currency: str
    lots: list[TaxLotDetail]
    reported_totals: ReportedTotals