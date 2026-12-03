"""Per-component Pershing cash tie-out (HE sweep / BC non-sweep ledgers)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from statement_pipeline.clients.models import ClientConfig, ReviewTieOutConfig
from statement_pipeline.pipeline.golden_xlsx import (
    HE_EXPECTED,
    comparison_cutoff,
    golden_bc_net,
    golden_de_cash_net,
    golden_he_net,
    golden_he_opening_contribution,
)
from statement_pipeline.models import Statement, StatementType, TxnType

_WITHDRAW_TYPES = frozenset(
    {TxnType.WITHDRAWAL, TxnType.TRANSFER_OUT, TxnType.FEE},
)

_SWEEP_TRANSFER_TOKENS = (
    "SWEEP",
    "BNY INSURED",
    "BNY",
    "DREYFUS",
    "DIRXX",
    "INSURED DEP",
)


class CashFlowSource(StrEnum):
    EXPORT = "export"
    GOLDEN = "golden"


@dataclass(frozen=True)
class ComponentTieOutResult:
    component: Literal["he", "bc"]
    account: str
    month: str
    statement_open: Decimal
    statement_close: Decimal
    export_net: Decimal
    mirrored_excluded: Decimal
    unexplained_residual: Decimal
    raw_residual: Decimal
    status: str
    mode: str
    detail: str
    source: CashFlowSource = CashFlowSource.EXPORT
    de_cash_net: Decimal = Decimal("0")
    sweep_transfer_net: Decimal = Decimal("0")
    timing_net: Decimal = Decimal("0")
    mmf_statement_income: Decimal | None = None
    mmf_income_gap: Decimal | None = None
    golden_opening_contribution: Decimal | None = None


def component_tie_out_key(part: ComponentTieOutResult) -> str:
    if part.mode and part.mode != part.component:
        return f"{part.account}:{part.month}:{part.component}:{part.mode}"
    return f"{part.account}:{part.month}:{part.component}"


def _tie_out_settings(client: ClientConfig) -> ReviewTieOutConfig:
    if client.review is not None:
        return client.review.tie_out
    return ReviewTieOutConfig()


def _signed_export(txn_type: TxnType, amount: Decimal) -> Decimal:
    if txn_type in _WITHDRAW_TYPES:
        return -abs(amount)
    return abs(amount)


def _txn_signed_export(txn) -> Decimal:  # noqa: ANN001 — Txn
    if "opening balance" in txn.description.lower():
        return Decimal("0")
    return _signed_export(txn.type, txn.amount)


def bc_export_mirrored_to_he(txn, st: Statement) -> bool:  # noqa: ANN001 — Txn
    """Rules only (no amount matching) for BC legs duplicated on HE exports."""
    if txn.route != "av_bank_cash_ledger":
        return False
    ac = (txn.activity_class or "").lower()
    desc = txn.description.upper()
    if ac == "interest_income" and (
        "FDIC" in desc or "BNY INSURED DEPOSITS INTEREST" in desc
    ):
        for t in st.pages.txns:
            if t.route != "av_unitized_fund":
                continue
            if (t.activity_class or "") != "sweep_interest_reinvest":
                continue
            if abs(t.amount - txn.amount) > Decimal("0.01"):
                continue
            if not (st.period_start <= t.date <= st.period_end):
                continue
            return True
        return False
    if ac == "cash_transfer" and any(
        token in desc for token in _SWEEP_TRANSFER_TOKENS
    ):
        return any(
            t.route == "av_unitized_fund"
            and (t.activity_class or "") in {"sweep_movement", "bank_sweep"}
            for t in st.pages.txns
        )
    return False


def _he_export_net(st: Statement) -> Decimal:
    net = Decimal("0")
    for txn in st.pages.txns:
        if txn.route != "av_unitized_fund":
            continue
        net += _txn_signed_export(txn)
    return net


def _bc_export_net_exclusive(st: Statement) -> tuple[Decimal, Decimal]:
    """Return (net exclusive of HE mirrors, mirrored absolute sum excluded from BC)."""
    net = Decimal("0")
    mirrored = Decimal("0")
    for txn in st.pages.txns:
        if txn.route != "av_bank_cash_ledger":
            continue
        signed = _txn_signed_export(txn)
        if bc_export_mirrored_to_he(txn, st):
            mirrored += signed
            continue
        net += signed
    return net, mirrored


def _activity_nets(
    st: Statement,
    client: ClientConfig,
    source: CashFlowSource,
) -> tuple[Decimal, Decimal, Decimal]:
    month = st.period_end.strftime("%b-%Y")
    suffix = st.export_context.account_number_masked[-4:]
    if source == CashFlowSource.GOLDEN:
        return (
            golden_he_net(suffix, month),
            golden_bc_net(suffix, month),
            Decimal("0"),
        )
    he_net = _he_export_net(st)
    bc_net, mirrored = _bc_export_net_exclusive(st)
    return he_net, bc_net, mirrored


def _de_cash_signed(txn) -> Decimal | None:  # noqa: ANN001 — Txn
    if txn.type == TxnType.BUY:
        return -abs(txn.amount)
    if txn.type == TxnType.SELL:
        return abs(txn.amount)
    if txn.type in (TxnType.DIVIDEND, TxnType.DISTRIBUTION):
        return abs(txn.amount)
    return None


def _de_cash_and_timing(st: Statement) -> tuple[Decimal, Decimal]:
    """DE settlement cash legs on BC roll-forward; timing = settle after period end."""
    cash = Decimal("0")
    timing = Decimal("0")
    ps, pe = st.period_start, st.period_end
    for txn in st.pages.txns:
        if txn.route != "av_direct_equity_txn":
            continue
        signed = _de_cash_signed(txn)
        if signed is None:
            continue
        if not (ps <= txn.date <= pe):
            continue
        if txn.settle_date is not None and txn.settle_date > pe:
            timing += signed
            continue
        cash += signed
    return cash, timing


def _he_reinvested_interest_net(st: Statement) -> Decimal:
    """HE sweep interest reinvest (duplicated deposit + income) excluded from cash counterpart."""
    net = Decimal("0")
    for txn in st.pages.txns:
        if txn.route != "av_unitized_fund":
            continue
        ac = (txn.activity_class or "").lower()
        desc = txn.description.upper()
        if ac in {"sweep_interest_reinvest", "sweep_fund_income"}:
            net += _txn_signed_export(txn)
        elif "INCOME REINVEST" in desc or (
            txn.type == TxnType.INTEREST and "REINVEST" in desc
        ):
            net += _txn_signed_export(txn)
    return net


def _he_trade_counterpart_net(st: Statement, *, source: CashFlowSource) -> Decimal:
    """Full HE sweep leg net less reinvested interest (DE buy/sell cash ↔ sweep)."""
    if source == CashFlowSource.GOLDEN:
        month = st.period_end.strftime("%b-%Y")
        suffix = st.export_context.account_number_masked[-4:]
        he_net = golden_he_net(suffix, month)
        return he_net
    he_net = _he_export_net(st)
    return he_net - _he_reinvested_interest_net(st)


def _sweep_transfer_non_sweep_net(st: Statement) -> Decimal:
    """Cash between sweep and non-sweep: mirrored BC sweep transfers; else HE leg by rule."""
    net = Decimal("0")
    bc_xfer_dates: set = set()
    for txn in st.pages.txns:
        if txn.route != "av_bank_cash_ledger":
            continue
        if (txn.activity_class or "") != "cash_transfer":
            continue
        desc = txn.description.upper()
        if not any(token in desc for token in _SWEEP_TRANSFER_TOKENS):
            continue
        if not bc_export_mirrored_to_he(txn, st):
            continue
        net += _txn_signed_export(txn)
        bc_xfer_dates.add(txn.date)
    for txn in st.pages.txns:
        if txn.route != "av_unitized_fund":
            continue
        ac = txn.activity_class or ""
        if ac not in {"bank_sweep", "sweep_movement"}:
            continue
        if "opening balance" in txn.description.upper():
            continue
        if "INTEREST" in txn.description.upper() and "REINVEST" in txn.description.upper():
            continue
        if txn.date in bc_xfer_dates:
            continue
        net -= _txn_signed_export(txn)
    return net


def _statement_bc_ledger_activity_net(st: Statement) -> Decimal:
    """Statement fee/income ledger activity (parsed at extract); not full non-MMF cash."""
    key = "statement_bc_ledger_activity_net"
    return st.reported_totals.txn_type_totals.get(key, Decimal("0"))


def _fmt(v: Decimal) -> str:
    return f"{v.quantize(Decimal('0.01'))}"


def _status(
    residual: Decimal,
    tol: Decimal,
    *,
    timing_net: Decimal = Decimal("0"),
) -> str:
    if abs(residual) <= tol:
        return "info"
    if timing_net and abs(residual - timing_net) <= tol:
        return "timing"
    return "fail"


def _exported_mmf_income_reinvest(st: Statement) -> Decimal:
    """Sum of exported HE income / reinvest legs (statement extract, not golden)."""
    total = Decimal("0")
    for txn in st.pages.txns:
        if txn.route != "av_unitized_fund":
            continue
        if txn.type == TxnType.INTEREST or (txn.activity_class or "") == "sweep_fund_income":
            total += abs(txn.amount)
    return total


def _resolve_mmf_he_residual(
    he_residual: Decimal,
    stmt_income: Decimal | None,
    exported_reinvest: Decimal,
    tol: Decimal,
) -> tuple[Decimal, str, str, Decimal | None]:
    """Residual after mmf_income_gap = statement income − exported reinvest (never from residual)."""
    if stmt_income is None:
        return he_residual, _status(he_residual, tol), "dreyfus_mmf_market_value", None
    income_gap = (stmt_income - exported_reinvest).quantize(Decimal("0.01"))
    mode = "dreyfus_mmf_market_value"
    if abs(he_residual + stmt_income) <= tol:
        mode = "dreyfus_mmf_market_value;mmf_income_not_exported"
        return Decimal("0"), "info", mode, income_gap
    if abs(he_residual + income_gap) <= tol:
        mode = "dreyfus_mmf_market_value;mmf_income_not_exported"
        return Decimal("0"), "info", mode, income_gap
    return (
        he_residual.quantize(Decimal("0.01")),
        "fail" if abs(he_residual) > tol else "info",
        mode,
        income_gap,
    )


def _resolve_golden_mmf_he_residual(
    raw_he_residual: Decimal,
    stmt_income: Decimal | None,
    opening_contrib: Decimal,
    tol: Decimal,
) -> tuple[Decimal, str, str, Decimal | None]:
    """Golden HE roll-forward: explain opening-balance contribution and statement MMF income."""
    mode = "dreyfus_mmf_market_value"
    if opening_contrib > 0:
        mode += ";golden_opening_contribution"
    adjusted = raw_he_residual + opening_contrib
    if stmt_income is not None and abs(adjusted + stmt_income) <= tol:
        mode += ";mmf_income_not_exported"
        return Decimal("0"), "info", mode, None
    if abs(adjusted) <= tol:
        return Decimal("0"), "info", mode, None
    return (
        raw_he_residual.quantize(Decimal("0.01")),
        "fail" if abs(raw_he_residual) > tol else "info",
        mode,
        None,
    )


def classify_pershing_component_tie_outs(
    st: Statement,
    client: ClientConfig,
    *,
    source: CashFlowSource = CashFlowSource.EXPORT,
) -> list[ComponentTieOutResult]:
    if st.statement_type != StatementType.BROKERAGE or st.institution != "Pershing":
        return []
    cfg = _tie_out_settings(client)
    tol = cfg.tolerance
    acct = st.export_context.account_number_masked or st.id
    month = st.period_end.strftime("%b-%Y")
    totals = st.reported_totals.txn_type_totals
    co = totals.get("cash_summary_opening")
    cc = totals.get("cash_summary_closing")
    if co is None or cc is None:
        return []

    he_net, bc_net, mirrored = _activity_nets(st, client, source)
    if source == CashFlowSource.EXPORT:
        de_cash, timing_net = _de_cash_and_timing(st)
    else:
        suffix = st.export_context.account_number_masked[-4:]
        month_key = st.period_end.strftime("%b-%Y")
        de_cash = golden_de_cash_net(suffix, month_key)
        timing_net = Decimal("0")
    out: list[ComponentTieOutResult] = []

    so = totals.get("sweep_subtotal_opening")
    sc = totals.get("sweep_subtotal_closing")
    use_he_counterpart = so is not None and sc is not None
    sweep_xfer = (
        -_he_trade_counterpart_net(st, source=source)
        if use_he_counterpart
        else (
            _sweep_transfer_non_sweep_net(st)
            if source == CashFlowSource.EXPORT
            else Decimal("0")
        )
    )
    mo = totals.get("mmf_market_value_opening")
    mc = totals.get("mmf_market_value_closing")

    if mo is not None and mc is not None:
        stmt_income = totals.get("mmf_statement_income")
        suffix = st.export_context.account_number_masked[-4:]
        raw_he_residual = mc - mo - he_net
        income_gap: Decimal | None = None
        he_cutoff_note = ""
        exported_reinvest = Decimal("0")
        opening_contrib = Decimal("0")
        if source == CashFlowSource.GOLDEN:
            cutoff = comparison_cutoff(
                client,
                account_suffix=suffix,
                export="he",
                expected_path=HE_EXPECTED,
                expected_sheet="he",
            )
            if cutoff is not None and st.period_end > cutoff:
                he_status = "golden_not_covered"
                he_residual = Decimal("0")
                he_mode = (
                    f"dreyfus_mmf_market_value;golden_not_covered;cutoff={cutoff.isoformat()}"
                )
                he_cutoff_note = (
                    f"; golden HE xlsx ends {cutoff.isoformat()} — "
                    f"no golden rows for {month}; statement MV Δ {_fmt(raw_he_residual)}"
                )
            else:
                opening_contrib = golden_he_opening_contribution(
                    suffix, month, mmf_open=mo, tol=tol
                )
                he_residual, he_status, he_mode, income_gap = _resolve_golden_mmf_he_residual(
                    raw_he_residual, stmt_income, opening_contrib, tol
                )
        else:
            exported_reinvest = _exported_mmf_income_reinvest(st)
            he_residual, he_status, he_mode, income_gap = _resolve_mmf_he_residual(
                raw_he_residual, stmt_income, exported_reinvest, tol
            )
        income_note = ""
        if stmt_income is not None:
            income_note = f"; statement MMF income {_fmt(stmt_income)}"
            if source == CashFlowSource.EXPORT:
                income_note += f"; exported reinvest {_fmt(exported_reinvest)}"
            if income_gap is not None:
                income_note += f"; mmf_income_gap {_fmt(income_gap)}"
        opening_note = ""
        if source == CashFlowSource.GOLDEN and "golden_opening_contribution" in he_mode:
            opening_contrib = golden_he_opening_contribution(
                suffix, month, mmf_open=mo, tol=tol
            )
            if opening_contrib > 0:
                opening_note = (
                    f"; golden_opening_contribution {_fmt(opening_contrib)} "
                    f"from he_expected Contribution row matching stmt open {_fmt(mo)}"
                )
        he_detail = (
            f"HE ({source.value}): statement unitized sweep MV open {_fmt(mo)} + activity net "
            f"{_fmt(he_net)} = {_fmt(mo + he_net)}; statement close {_fmt(mc)}; "
            f"raw residual {_fmt(raw_he_residual)}{income_note}{opening_note}{he_cutoff_note}"
        )
        if he_mode.endswith("mmf_income_not_exported"):
            he_detail += (
                f"; mmf_income_not_exported: {_fmt(stmt_income or Decimal('0'))} "
                "from statement income line"
            )
        out.append(
            ComponentTieOutResult(
                component="he",
                account=acct,
                month=month,
                statement_open=mo,
                statement_close=mc,
                export_net=he_net,
                mirrored_excluded=Decimal("0"),
                unexplained_residual=he_residual,
                raw_residual=raw_he_residual.quantize(Decimal("0.01")),
                status=he_status,
                mode=he_mode,
                detail=he_detail,
                source=source,
                mmf_statement_income=stmt_income,
                mmf_income_gap=income_gap,
                golden_opening_contribution=(
                    opening_contrib if opening_contrib > 0 else None
                ),
            )
        )
        stmt_bc = _statement_bc_ledger_activity_net(st)
        bc_residual = (stmt_bc if stmt_bc is not None else Decimal("0")) - bc_net
        bc_detail = (
            f"BC ({source.value}): statement fee/income ledger net "
            f"{_fmt(stmt_bc or Decimal('0'))} − activity BC net {_fmt(bc_net)} "
            f"(excludes {_fmt(mirrored)} mirrored to HE); residual {_fmt(bc_residual)}"
        )
        out.append(
            ComponentTieOutResult(
                component="bc",
                account=acct,
                month=month,
                statement_open=(co - mo),
                statement_close=(cc - mc),
                export_net=bc_net,
                mirrored_excluded=mirrored,
                unexplained_residual=bc_residual.quantize(Decimal("0.01")),
                raw_residual=bc_residual.quantize(Decimal("0.01")),
                status=_status(bc_residual, tol),
                mode="dreyfus_bc_fee_ledger",
                detail=bc_detail,
                source=source,
            )
        )
        return out

    if so is not None and sc is not None:
        he_residual = sc - so - he_net
        src_tag = f" ({source.value})"
        he_detail = (
            f"HE{src_tag}: statement insured sweep open {_fmt(so)} + activity net {_fmt(he_net)} "
            f"= {_fmt(so + he_net)}; statement sweep close {_fmt(sc)}; "
            f"residual {_fmt(he_residual)}"
        )
        hres = he_residual.quantize(Decimal("0.01"))
        out.append(
            ComponentTieOutResult(
                component="he",
                account=acct,
                month=month,
                statement_open=so,
                statement_close=sc,
                export_net=he_net,
                mirrored_excluded=Decimal("0"),
                unexplained_residual=hres,
                raw_residual=hres,
                status=_status(he_residual, tol),
                mode="bny_sweep_subtotal",
                detail=he_detail,
                source=source,
            )
        )
        nso, nsc = co - so, cc - sc
        raw_bc = (nsc - nso) - bc_net - de_cash - sweep_xfer
        bc_residual = raw_bc
        bc_status = _status(bc_residual, tol, timing_net=timing_net)
        if bc_status == "timing":
            bc_residual = (raw_bc - timing_net).quantize(Decimal("0.01"))
        else:
            bc_residual = raw_bc.quantize(Decimal("0.01"))
        he_part = "HE counterpart" if use_he_counterpart else "sweep xfer"
        bc_detail = (
            f"BC ({source.value}): statement non-sweep open {_fmt(nso)} + BC net {_fmt(bc_net)} "
            f"+ DE cash {_fmt(de_cash)} + {he_part} {_fmt(sweep_xfer)} "
            f"(excludes {_fmt(mirrored)} mirrored FDIC from BC net) = "
            f"{_fmt(nso + bc_net + de_cash + sweep_xfer)}; non-sweep close {_fmt(nsc)}; "
            f"residual {_fmt(raw_bc)}"
        )
        if timing_net:
            bc_detail += f"; timing (DE settle after period end) {_fmt(timing_net)}"
        out.append(
            ComponentTieOutResult(
                component="bc",
                account=acct,
                month=month,
                statement_open=nso,
                statement_close=nsc,
                export_net=bc_net,
                mirrored_excluded=mirrored,
                unexplained_residual=bc_residual,
                raw_residual=raw_bc.quantize(Decimal("0.01")),
                status=bc_status,
                mode="bny_non_sweep_rollforward",
                detail=bc_detail,
                source=source,
                de_cash_net=de_cash,
                sweep_transfer_net=sweep_xfer,
                timing_net=timing_net,
            )
        )
        stmt_ledger = _statement_bc_ledger_activity_net(st)
        ledger_residual = stmt_ledger - bc_net
        ledger_detail = (
            f"BC ledger ({source.value}): statement fee/paper ledger net {_fmt(stmt_ledger)} "
            f"− activity BC net {_fmt(bc_net)}; residual {_fmt(ledger_residual)}"
        )
        out.append(
            ComponentTieOutResult(
                component="bc",
                account=acct,
                month=month,
                statement_open=nso,
                statement_close=nsc,
                export_net=bc_net,
                mirrored_excluded=mirrored,
                unexplained_residual=ledger_residual.quantize(Decimal("0.01")),
                raw_residual=ledger_residual.quantize(Decimal("0.01")),
                status=_status(ledger_residual, tol),
                mode="statement_bc_ledger",
                detail=ledger_detail,
                source=source,
            )
        )
    return out


def resolve_pershing_account_key(st: Statement, client: ClientConfig) -> str:
    masked = st.export_context.account_number_masked or ""
    suffix = masked[-4:] if len(masked) >= 4 else masked
    for key, acct in client.accounts.items():
        if acct.account_suffix == suffix:
            return key
    if len(client.accounts) == 1:
        return next(iter(client.accounts))
    msg = f"cannot resolve Pershing account from masked label {masked!r}"
    raise ValueError(msg)


def pick_canonical_component_tie_out(
    matches: list[ComponentTieOutResult],
    *,
    client: ClientConfig,
    account_key: str,
    component: Literal["he", "bc"],
) -> ComponentTieOutResult | None:
    if not matches:
        return None
    acct = client.accounts[account_key]
    if component == "bc":
        modes = acct.tie_out_bc_canonical_modes
        if modes:
            for mode in modes:
                hit = next((c for c in matches if c.mode == mode), None)
                if hit is not None:
                    return hit
        for mode in ("dreyfus_bc_fee_ledger", "bny_non_sweep_rollforward"):
            hit = next((c for c in matches if c.mode == mode), None)
            if hit is not None:
                return hit
        return next((c for c in matches if c.mode != "statement_bc_ledger"), None)
    return next((c for c in matches if c.mode != "statement_bc_ledger"), None) or matches[0]


def canonical_pershing_export_tie_outs(
    st: Statement,
    client: ClientConfig,
) -> list[ComponentTieOutResult]:
    """Canonical HE/BC export tie-outs (same selection as build_tie_out_compare)."""
    account_key = resolve_pershing_account_key(st, client)
    all_parts = classify_pershing_component_tie_outs(st, client, source=CashFlowSource.EXPORT)
    out: list[ComponentTieOutResult] = []
    for component in ("he", "bc"):
        matches = [c for c in all_parts if c.component == component]
        pick = pick_canonical_component_tie_out(
            matches,
            client=client,
            account_key=account_key,
            component=component,
        )
        if pick is not None:
            out.append(pick)
    return out


def component_for_route(route: str) -> Literal["he", "bc", "de", "none"]:
    if route == "av_unitized_fund":
        return "he"
    if route == "av_bank_cash_ledger":
        return "bc"
    if route == "av_direct_equity_txn":
        return "de"
    return "none"