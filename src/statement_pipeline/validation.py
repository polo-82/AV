"""Declarative validation / tie-out checks over canonical statements."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date as Date
from decimal import Decimal
from typing import TypeVar

from statement_pipeline.models import (
    Holding,
    SourceRef,
    Statement,
    StatementType,
    Txn,
    TxnType,
    ValidationCheckResult,
)

DEFAULT_TOLERANCE = Decimal("0.00")

# Cash-like txn types affect balance rollforward (signed by amount).
CASH_ROLLFORWARD_TYPES = frozenset(
    {
        TxnType.DEPOSIT,
        TxnType.WITHDRAWAL,
        TxnType.DIVIDEND,
        TxnType.INTEREST,
        TxnType.FEE,
        TxnType.TRANSFER_IN,
        TxnType.TRANSFER_OUT,
        TxnType.OTHER,
    }
)


@dataclass(frozen=True)
class CheckConfig:
    check_id: str
    tolerance: Decimal = DEFAULT_TOLERANCE
    enabled: bool = True


@dataclass
class ValidationContext:
    statement: Statement
    configs: dict[str, CheckConfig]

    def tolerance_for(self, check_id: str) -> Decimal:
        cfg = self.configs.get(check_id)
        if cfg is None:
            return DEFAULT_TOLERANCE
        return cfg.tolerance


CheckFn = Callable[[ValidationContext], ValidationCheckResult | None]

RowT = TypeVar("RowT", Txn, Holding)


def _within_tolerance(expected: Decimal, actual: Decimal, tolerance: Decimal) -> bool:
    return abs(expected - actual) <= tolerance


def _fmt_decimal(v: Decimal) -> str:
    return format(v, "f")


def _source_refs_from_pages(statement: Statement) -> list[SourceRef]:
    refs: list[SourceRef] = []
    for txn in statement.pages.txns:
        refs.append(txn.source_ref)
    for h in statement.pages.holdings:
        refs.append(h.source_ref)
    for lot in statement.pages.tax_lots:
        refs.append(lot.source_ref)
    for ff in statement.pages.fund_flows:
        refs.append(ff.source_ref)
    return refs


def check_cash_rollforward(ctx: ValidationContext) -> ValidationCheckResult | None:
    """opening + sum(cash-affecting txns) == closing when all three are present."""
    st = ctx.statement
    if st.statement_type != StatementType.BANK:
        return None
    opening = st.reported_totals.opening_balance
    closing = st.reported_totals.closing_balance
    if opening is None or closing is None:
        return ValidationCheckResult(
            check_id="cash_rollforward",
            passed=False,
            message="opening_balance and closing_balance required for bank statements",
            tolerance=ctx.tolerance_for("cash_rollforward"),
        )
    net = sum(
        (t.amount for t in st.pages.txns if t.type in CASH_ROLLFORWARD_TYPES),
        start=Decimal("0"),
    )
    expected_close = opening + net
    tol = ctx.tolerance_for("cash_rollforward")
    passed = _within_tolerance(expected_close, closing, tol)
    return ValidationCheckResult(
        check_id="cash_rollforward",
        passed=passed,
        expected=_fmt_decimal(expected_close),
        actual=_fmt_decimal(closing),
        diff=_fmt_decimal(expected_close - closing),
        tolerance=tol,
        source_refs=[t.source_ref for t in st.pages.txns],
        message=None if passed else "Cash rollforward does not tie to reported closing balance",
    )


def check_holdings_market_value(ctx: ValidationContext) -> ValidationCheckResult | None:
    st = ctx.statement
    reported = st.reported_totals.total_market_value
    if reported is None:
        return None
    holdings = st.pages.holdings
    if not holdings:
        return ValidationCheckResult(
            check_id="holdings_market_value_total",
            passed=False,
            expected=_fmt_decimal(reported),
            actual="0",
            diff=_fmt_decimal(reported),
            tolerance=ctx.tolerance_for("holdings_market_value_total"),
            message="Reported total market value but no holdings rows",
        )
    actual = sum((h.market_value for h in holdings), start=Decimal("0"))
    tol = ctx.tolerance_for("holdings_market_value_total")
    passed = _within_tolerance(reported, actual, tol)
    return ValidationCheckResult(
        check_id="holdings_market_value_total",
        passed=passed,
        expected=_fmt_decimal(reported),
        actual=_fmt_decimal(actual),
        diff=_fmt_decimal(reported - actual),
        tolerance=tol,
        source_refs=[h.source_ref for h in holdings],
        message=None if passed else "Sum of holdings market value differs from reported total",
    )


def check_txn_type_bucket_totals(ctx: ValidationContext) -> ValidationCheckResult | None:
    st = ctx.statement
    reported = st.reported_totals.txn_type_totals
    if not reported:
        return None
    sums: dict[str, Decimal] = {}
    for t in st.pages.txns:
        key = t.type.value
        sums[key] = sums.get(key, Decimal("0")) + t.amount
    tol = ctx.tolerance_for("txn_type_bucket_totals")
    refs = [t.source_ref for t in st.pages.txns]
    all_pass = True
    details: list[str] = []
    for bucket, expected in reported.items():
        actual = sums.get(bucket, Decimal("0"))
        if not _within_tolerance(expected, actual, tol):
            all_pass = False
            details.append(
                f"{bucket}: expected {_fmt_decimal(expected)}, actual {_fmt_decimal(actual)}"
            )
    return ValidationCheckResult(
        check_id="txn_type_bucket_totals",
        passed=all_pass,
        expected=str({k: _fmt_decimal(v) for k, v in reported.items()}),
        actual=str({k: _fmt_decimal(v) for k, v in sums.items() if k in reported}),
        diff=None if all_pass else "; ".join(details),
        tolerance=tol,
        source_refs=refs,
        message=None if all_pass else "Per-type txn totals do not match reported buckets",
    )


def check_row_counts(ctx: ValidationContext) -> ValidationCheckResult | None:
    st = ctx.statement
    reported = st.reported_totals.row_counts
    if not reported:
        return None
    actual_counts = {
        "txns": len(st.pages.txns),
        "holdings": len(st.pages.holdings),
        "tax_lots": len(st.pages.tax_lots),
        "tax_lot_details": len(st.pages.tax_lot_details),
        "fund_flows": len(st.pages.fund_flows),
    }
    all_pass = True
    mismatches: list[str] = []
    for key, expected in reported.items():
        actual = actual_counts.get(key, 0)
        if actual != expected:
            all_pass = False
            mismatches.append(f"{key}: expected {expected}, actual {actual}")
    return ValidationCheckResult(
        check_id="row_counts",
        passed=all_pass,
        expected=str(reported),
        actual=str({k: actual_counts.get(k, 0) for k in reported}),
        diff=None if all_pass else "; ".join(mismatches),
        tolerance=Decimal("0"),
        source_refs=_source_refs_from_pages(st),
        message=None if all_pass else "Row counts do not match reported counts",
    )


def _row_fingerprint_txn(txn: Txn) -> tuple[object, ...]:
    return (
        txn.date,
        txn.amount,
        txn.description,
        txn.source_ref.page,
        txn.source_ref.line_index,
    )


def _row_fingerprint_holding(h: Holding) -> tuple[object, ...]:
    sec = h.security_ref
    return (h.as_of, sec.ticker or sec.symbol or sec.name, h.quantity, h.market_value)


def check_duplicate_rows(ctx: ValidationContext) -> ValidationCheckResult:
    st = ctx.statement
    dup_sources: list[SourceRef] = []
    found_dup = False

    def scan(rows: list[RowT], fp: Callable[[RowT], tuple[object, ...]]) -> None:
        nonlocal found_dup
        seen: dict[tuple[object, ...], SourceRef] = {}
        for row in rows:
            key = fp(row)
            ref = row.source_ref
            if key in seen:
                found_dup = True
                dup_sources.append(ref)
                dup_sources.append(seen[key])
            else:
                seen[key] = ref

    scan(st.pages.txns, _row_fingerprint_txn)
    scan(st.pages.holdings, _row_fingerprint_holding)
    return ValidationCheckResult(
        check_id="duplicate_rows",
        passed=not found_dup,
        expected="no duplicate rows",
        actual="duplicates found" if found_dup else "unique rows",
        tolerance=Decimal("0"),
        source_refs=dup_sources,
        message=None if not found_dup else "Duplicate rows detected",
    )


def check_ocr_confidence(ctx: ValidationContext) -> ValidationCheckResult:
    st = ctx.statement
    flagged: list[SourceRef] = []
    for txn in st.pages.txns:
        ref = txn.source_ref
        if ref.low_confidence:
            flagged.append(ref)
    for lot in st.pages.tax_lots:
        if lot.source_ref.low_confidence:
            flagged.append(lot.source_ref)
    return ValidationCheckResult(
        check_id="ocr_confidence",
        passed=not flagged,
        expected="no low-confidence OCR rows",
        actual=f"{len(flagged)} low-confidence OCR row(s)" if flagged else "none",
        tolerance=Decimal("0"),
        source_refs=flagged,
        message=None if not flagged else "OCR-derived rows need manual review",
    )


def check_required_fields(ctx: ValidationContext) -> ValidationCheckResult:
    st = ctx.statement
    bad_refs: list[SourceRef] = []
    issues: list[str] = []

    if not st.currency.strip():
        issues.append("statement.currency")
    if st.period_start > st.period_end:
        issues.append("period_start after period_end")

    for txn in st.pages.txns:
        if not txn.description.strip():
            bad_refs.append(txn.source_ref)
            issues.append(f"txn missing description page {txn.source_ref.page}")
        if not txn.currency.strip():
            bad_refs.append(txn.source_ref)
            issues.append(f"txn missing currency page {txn.source_ref.page}")

    for h in st.pages.holdings:
        if not h.security_ref.name.strip():
            bad_refs.append(h.source_ref)
            issues.append(f"holding missing security name page {h.source_ref.page}")

    passed = len(issues) == 0
    return ValidationCheckResult(
        check_id="required_fields",
        passed=passed,
        expected="all required fields present",
        actual="; ".join(issues) if issues else "ok",
        tolerance=Decimal("0"),
        source_refs=bad_refs,
        message=None if passed else "Required field validation failed",
    )


def check_dates_within_period(ctx: ValidationContext) -> ValidationCheckResult:
    st = ctx.statement
    start, end = st.period_start, st.period_end
    bad_refs: list[SourceRef] = []
    for txn in st.pages.txns:
        if txn.date < start or txn.date > end:
            bad_refs.append(txn.source_ref)
        if txn.settle_date is not None and (txn.settle_date < start or txn.settle_date > end):
            bad_refs.append(txn.source_ref)
    for h in st.pages.holdings:
        if h.as_of < start or h.as_of > end:
            bad_refs.append(h.source_ref)
    for lot in st.pages.tax_lots:
        if lot.acquired_date > end:
            bad_refs.append(lot.source_ref)
    for ff in st.pages.fund_flows:
        if ff.date < start or ff.date > end:
            bad_refs.append(ff.source_ref)
    passed = len(bad_refs) == 0
    return ValidationCheckResult(
        check_id="dates_within_period",
        passed=passed,
        expected=f"dates within {start}..{end}",
        actual=f"{len(bad_refs)} out-of-period row(s)" if bad_refs else "ok",
        tolerance=Decimal("0"),
        source_refs=bad_refs,
        message=None if passed else "One or more row dates fall outside the statement period",
    )


def check_tax_lot_quantities_positive(ctx: ValidationContext) -> ValidationCheckResult | None:
    st = ctx.statement
    if st.statement_type != StatementType.TAX_LOT:
        return None
    bad: list[SourceRef] = []
    for lot in st.pages.tax_lots:
        if lot.quantity == 0:
            bad.append(lot.source_ref)
    passed = len(bad) == 0
    return ValidationCheckResult(
        check_id="tax_lot_sanity",
        passed=passed,
        expected="non-zero quantity",
        actual=f"{len(bad)} invalid lot(s)" if bad else "ok",
        tolerance=Decimal("0"),
        source_refs=bad,
        message=None if passed else "Invalid tax lot quantity or cost basis",
    )


# PE: sum of flows by type vs reported buckets could reuse txn_type_bucket_totals on fund_flows
def check_pe_flow_buckets(ctx: ValidationContext) -> ValidationCheckResult | None:
    st = ctx.statement
    if st.statement_type != StatementType.PE:
        return None
    reported = st.reported_totals.txn_type_totals
    if not reported:
        return None
    sums: dict[str, Decimal] = {}
    for ff in st.pages.fund_flows:
        key = ff.flow_type.value
        sums[key] = sums.get(key, Decimal("0")) + ff.amount
    tol = ctx.tolerance_for("pe_flow_bucket_totals")
    all_pass = True
    details: list[str] = []
    for bucket, expected in reported.items():
        actual = sums.get(bucket, Decimal("0"))
        if not _within_tolerance(expected, actual, tol):
            all_pass = False
            details.append(
                f"{bucket}: expected {_fmt_decimal(expected)}, actual {_fmt_decimal(actual)}"
            )
    return ValidationCheckResult(
        check_id="pe_flow_bucket_totals",
        passed=all_pass,
        expected=str(reported),
        actual=str(sums),
        diff=None if all_pass else "; ".join(details),
        tolerance=tol,
        source_refs=[ff.source_ref for ff in st.pages.fund_flows],
        message=None if all_pass else "PE flow buckets do not match reported totals",
    )


def check_template_not_registered(ctx: ValidationContext) -> ValidationCheckResult | None:
    st = ctx.statement
    bad = [i for i in st.pages.issues if i.code == "template_not_registered"]
    counts = st.reported_totals.pending_export_by_template
    passed = not bad
    return ValidationCheckResult(
        check_id="template_not_registered",
        passed=passed,
        expected="all export routes have registered templates",
        actual=str(counts) if counts else ("ok" if passed else f"{len(bad)} pending"),
        tolerance=Decimal("0"),
        source_refs=[i.source_ref for i in bad],
        message=None if passed else "One or more txns target an unregistered AV template",
    )


def check_av_secmaster_staleness(ctx: ValidationContext) -> ValidationCheckResult | None:
    """Warn when bundled AV SecMaster as-of date is more than one calendar day old."""
    as_of = ctx.statement.reference_as_of.get("av_secmaster")
    if as_of is None:
        return None
    age_days = (Date.today() - as_of).days
    passed = age_days <= 1
    return ValidationCheckResult(
        check_id="av_secmaster_staleness",
        passed=passed,
        expected="as_of within 1 day",
        actual=f"{as_of.isoformat()} ({age_days} days old)",
        tolerance=Decimal("0"),
        message=None
        if passed
        else "AV SecMaster reference is stale; refresh daily from AV",
    )


REGISTERED_CHECKS: list[CheckFn] = [
    check_template_not_registered,
    check_av_secmaster_staleness,
    check_ocr_confidence,
    check_required_fields,
    check_dates_within_period,
    check_duplicate_rows,
    check_cash_rollforward,
    check_holdings_market_value,
    check_txn_type_bucket_totals,
    check_row_counts,
    check_tax_lot_quantities_positive,
    check_pe_flow_buckets,
]

DEFAULT_CHECK_CONFIGS: dict[str, CheckConfig] = {
    c.check_id: c
    for c in [
        CheckConfig("cash_rollforward", Decimal("0.00")),
        CheckConfig("holdings_market_value_total", Decimal("0.01")),
        CheckConfig("txn_type_bucket_totals", Decimal("0.00")),
        CheckConfig("row_counts", Decimal("0")),
        CheckConfig("duplicate_rows", Decimal("0")),
        CheckConfig("ocr_confidence", Decimal("0")),
        CheckConfig("av_secmaster_staleness", Decimal("0")),
        CheckConfig("template_not_registered", Decimal("0")),
        CheckConfig("required_fields", Decimal("0")),
        CheckConfig("dates_within_period", Decimal("0")),
        CheckConfig("tax_lot_sanity", Decimal("0")),
        CheckConfig("pe_flow_bucket_totals", Decimal("0.00")),
    ]
}


def run_validation(
    statement: Statement,
    configs: dict[str, CheckConfig] | None = None,
) -> list[ValidationCheckResult]:
    merged = dict(DEFAULT_CHECK_CONFIGS)
    if configs:
        merged.update(configs)
    ctx = ValidationContext(statement=statement, configs=merged)
    results: list[ValidationCheckResult] = []
    for fn in REGISTERED_CHECKS:
        # derive check_id from first result — skip disabled
        res = fn(ctx)
        if res is None:
            continue
        cfg = merged.get(res.check_id)
        if cfg is not None and not cfg.enabled:
            continue
        if cfg is not None:
            res = res.model_copy(update={"tolerance": cfg.tolerance})
        results.append(res)
    return results


def any_check_failed(results: list[ValidationCheckResult]) -> bool:
    return any(not r.passed for r in results)