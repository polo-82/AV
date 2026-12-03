"""Build canonical Statement after custodian-specific parse (shared downstream)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from statement_pipeline.extractors.tax_lot_excel.types import TaxLotParseResult
from statement_pipeline.models import Statement, StatementPages, StatementType


def statement_from_parse(path: Path, parsed: TaxLotParseResult) -> Statement:
    source_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    totals = parsed.reported_totals.model_copy()
    totals.excel_format = parsed.reader_id
    return Statement(
        id=f"excel-taxlots-{parsed.reader_id}-{parsed.as_of.isoformat()}",
        source_file=str(path.resolve()),
        source_sha256=source_sha,
        institution=parsed.institution,
        account_ref=parsed.account_ref,
        statement_type=StatementType.TAX_LOT,
        period_start=parsed.as_of,
        period_end=parsed.as_of,
        currency=parsed.currency,
        reported_totals=totals,
        pages=StatementPages(tax_lot_details=parsed.lots),
    )