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
    _st: Statement,
    _client: ClientConfig,
    *,
    account_suffix: str,
    month: str,
    use_cache: bool = False,
) -> list[MissingRowRef]:
    return []