"""Tie-out residual attribution (golden parity not bundled in public repo)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from statement_pipeline.clients.models import ClientConfig
from statement_pipeline.models import Statement


@dataclass(frozen=True)
class MissingRowRef:
    export_key: str
    txn_type: str
    amount: Decimal
    txn_date: str
    cash_impact: Decimal
    detail: str


def attribute_residual_missing_rows(
    statement: Statement,
    client: ClientConfig,
    *,
    account_suffix: str,
    month: str,
    residual: Decimal | None = None,
    tolerance: Decimal | None = None,
    use_cache: bool = False,
) -> tuple[list[MissingRowRef], str] | None:
    """Explain a residual from missing golden rows, or return None.

    The public snapshot has no golden workbook to attribute against, so this
    returns None. Callers must leave the residual unchanged — an explanation is
    text beside the number, never a plug.
    """
    del statement, client, account_suffix, month, residual, tolerance, use_cache
    return None
