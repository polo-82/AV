"""Pershing cash tie-out (per-component; legacy aggregate wrapper)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from statement_pipeline.clients.models import ClientConfig
from statement_pipeline.models import Statement, StatementType, TxnType
from statement_pipeline.pipeline.component_tie_out import (
    CashFlowSource,
    ComponentTieOutResult,
    canonical_pershing_export_tie_outs,
    classify_pershing_component_tie_outs,
)

_CASH_ROUTES = frozenset({"av_bank_cash_ledger", "av_unitized_fund"})
_WITHDRAW_TYPES = frozenset(
    {TxnType.WITHDRAWAL, TxnType.TRANSFER_OUT, TxnType.FEE},
)


@dataclass(frozen=True)
class CashTieOutResult:
    account: str
    month: str
    summary_open: Decimal | None
    summary_close: Decimal | None
    signed_activity: Decimal
    difference: Decimal
    status: str
    classification: str
    explained_reasons: tuple[str, ...]
    unexplained_residual: Decimal
    detail: str
    explained_by_missing_rows: str = ""
    components: tuple[ComponentTieOutResult, ...] = ()


def _signed_cash_activity(st: Statement) -> Decimal:
    net = Decimal("0")
    for txn in st.pages.txns:
        if txn.route not in _CASH_ROUTES:
            continue
        if "opening balance" in txn.description.lower():
            continue
        if txn.type in _WITHDRAW_TYPES:
            net -= abs(txn.amount)
        else:
            net += abs(txn.amount)
    return net


def cash_summary_rollforward(
    st: Statement,
) -> tuple[Decimal, Decimal, Decimal, Decimal] | None:
    """Return opening, closing, signed activity, and closing − (opening + activity).

    Zero is a reported balance. Missing opening or closing returns None so the
    caller cannot treat a gap as a residual of zero.
    """
    totals = st.reported_totals.txn_type_totals
    opening = totals.get("cash_summary_opening")
    closing = totals.get("cash_summary_closing")
    if opening is None or closing is None:
        return None
    activity = _signed_cash_activity(st)
    residual = (closing - (opening + activity)).quantize(Decimal("0.01"))
    return opening, closing, activity, residual


def _he_signed_activity(st: Statement) -> Decimal:
    net = Decimal("0")
    for txn in st.pages.txns:
        if txn.route != "av_unitized_fund":
            continue
        if "opening balance" in txn.description.lower():
            continue
        if txn.type in _WITHDRAW_TYPES:
            net -= abs(txn.amount)
        else:
            net += abs(txn.amount)
    return net


def _bc_signed_activity(st: Statement) -> Decimal:
    net = Decimal("0")
    for txn in st.pages.txns:
        if txn.route != "av_bank_cash_ledger":
            continue
        if "opening balance" in txn.description.lower():
            continue
        if txn.type in _WITHDRAW_TYPES:
            net -= abs(txn.amount)
        else:
            net += abs(txn.amount)
    return net


def _sweep_non_sweep_change(st: Statement) -> Decimal | None:
    totals = st.reported_totals.txn_type_totals
    co = totals.get("cash_summary_opening")
    cc = totals.get("cash_summary_closing")
    so = totals.get("sweep_subtotal_opening")
    sc = totals.get("sweep_subtotal_closing")
    if co is None or cc is None or so is None or sc is None:
        return None
    return (cc - sc) - (co - so)


def _non_mmf_cash_change(st: Statement) -> Decimal | None:
    totals = st.reported_totals.txn_type_totals
    co = totals.get("cash_summary_opening")
    cc = totals.get("cash_summary_closing")
    mo = totals.get("mmf_market_value_opening")
    mc = totals.get("mmf_market_value_closing")
    if co is None or cc is None or mo is None or mc is None:
        return None
    return (cc - mc) - (co - mo)


def _mmf_market_value_change(st: Statement) -> Decimal | None:
    totals = st.reported_totals.txn_type_totals
    mo = totals.get("mmf_market_value_opening")
    mc = totals.get("mmf_market_value_closing")
    if mo is None or mc is None:
        return None
    return mc - mo


def _fdic_dual_interest_amount(st: Statement) -> Decimal:
    he_amts = {
        abs(t.amount)
        for t in st.pages.txns
        if t.route == "av_unitized_fund" and "FDIC" in t.description.upper()
    }
    for t in st.pages.txns:
        if t.route != "av_bank_cash_ledger":
            continue
        if "FDIC" not in t.description.upper():
            continue
        amt = abs(t.amount)
        if amt in he_amts:
            return amt
    return Decimal("0")


def classify_pershing_cash_tie_out(
    st: Statement,
    client: ClientConfig,
) -> CashTieOutResult | None:
    """Aggregate view using canonical HE/BC export tie-outs only."""
    if st.statement_type != StatementType.BROKERAGE or st.institution != "Pershing":
        return None
    components = canonical_pershing_export_tie_outs(st, client)
    if not components:
        return None
    tol = client.review.tie_out.tolerance if client.review else Decimal("0.01")
    rolled = cash_summary_rollforward(st)
    if rolled is None:
        co = None
        cc = None
        activity = _signed_cash_activity(st)
        difference = Decimal("0")
    else:
        co, cc, activity, difference = rolled
    worst = max(components, key=lambda c: abs(c.unexplained_residual))
    status = "fail" if any(c.status == "fail" for c in components) else "info"
    if all(abs(c.unexplained_residual) <= tol for c in components):
        status = "info"
    classification = ";".join(f"{c.component}:{c.mode}" for c in components)
    detail = " | ".join(c.detail for c in components)
    diagnostics = classify_pershing_component_tie_outs(
        st, client, source=CashFlowSource.EXPORT
    )
    return CashTieOutResult(
        account=worst.account,
        month=worst.month,
        summary_open=co,
        summary_close=cc,
        signed_activity=activity,
        difference=difference,
        status=status,
        classification=classification,
        explained_reasons=tuple(c.mode for c in components),
        unexplained_residual=worst.unexplained_residual,
        detail=detail,
        components=tuple(diagnostics),
    )