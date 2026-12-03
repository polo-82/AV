"""Evidence rows behind Pershing cash tie-out explainers (anti-plug checks)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from statement_pipeline.models import Statement, TxnType

_WITHDRAW_TYPES = frozenset(
    {TxnType.WITHDRAWAL, TxnType.TRANSFER_OUT, TxnType.FEE},
)


@dataclass(frozen=True)
class ExplainerRow:
    export: str
    date: str
    txn_type: str
    amount: Decimal
    description: str


def _signed_amount(txn_type: TxnType, amount: Decimal) -> Decimal:
    return -abs(amount) if txn_type in _WITHDRAW_TYPES else abs(amount)


def bc_ledger_explainer_rows(st: Statement) -> list[ExplainerRow]:
    rows: list[ExplainerRow] = []
    for txn in st.pages.txns:
        if txn.route != "av_bank_cash_ledger":
            continue
        if "opening balance" in txn.description.lower():
            continue
        rows.append(
            ExplainerRow(
                export="av_bank_cash_ledger",
                date=txn.date.isoformat(),
                txn_type=txn.type.value,
                amount=_signed_amount(txn.type, txn.amount),
                description=txn.description[:80],
            )
        )
    return rows


def bc_ledger_explainer_net(st: Statement) -> Decimal:
    return sum((r.amount for r in bc_ledger_explainer_rows(st)), start=Decimal("0"))


def he_signed_explainer_rows(st: Statement) -> list[ExplainerRow]:
    rows: list[ExplainerRow] = []
    for txn in st.pages.txns:
        if txn.route != "av_unitized_fund":
            continue
        if "opening balance" in txn.description.lower():
            continue
        rows.append(
            ExplainerRow(
                export="av_unitized_fund",
                date=txn.date.isoformat(),
                txn_type=txn.type.value,
                amount=_signed_amount(txn.type, txn.amount),
                description=txn.description[:80],
            )
        )
    return rows


def he_signed_explainer_net(st: Statement) -> Decimal:
    return sum((r.amount for r in he_signed_explainer_rows(st)), start=Decimal("0"))