"""Classify pipeline/golden diffs against a live AV snapshot."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any

from statement_pipeline.av_snapshot.models import AvModule, AvSnapshot, AvTransaction
from statement_pipeline.av_snapshot.row_map import account_suffix_from_txn
from statement_pipeline.golden.dates import business_days_apart, parse_row_date


class ReconcileClass(StrEnum):
    AFTER_CUTOFF = "after_cutoff"
    IN_AV_DATE_SHIFT = "in_av_date_shift"
    IN_AV_OTHER_MODULE = "in_av_other_module"
    NOT_IN_AV = "not_in_av"
    GOLDEN_IN_LIVE_AV = "golden_in_live_av"
    GOLDEN_NOT_IN_LIVE_AV = "golden_not_in_live_av"


def _amount_norm(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value).replace(",", "")).quantize(Decimal("0.01"))
    except Exception:
        return None


def _security_key(isin: str | None, cusip: str | None, symbol: str | None, name: str | None) -> str:
    for part in (isin, cusip, symbol, name):
        if part and str(part).strip():
            return str(part).strip().upper()
    return ""


def _pipeline_to_fields(
    row: dict[str, str],
    export: str,
) -> tuple[str, AvModule, date | None, Decimal | None, str, str]:
    module = AvModule(export)
    dt = parse_row_date(row.get("transaction_date"))
    amt = _amount_norm(row.get("amount"))
    acct = row.get("account", "")
    digits = "".join(ch for ch in acct if ch.isdigit())
    suffix = digits[-4:] if len(digits) >= 4 else acct
    sec = _security_key(
        row.get("isin") or None,
        row.get("cusip") or None,
        row.get("symbol") or None,
        row.get("security_or_fund_name") or None,
    )
    return suffix, module, dt, amt, sec, row.get("transaction_type", "")


def _txn_match_security(txn: AvTransaction, sec_key: str) -> bool:
    if not sec_key:
        return True
    txn_key = _security_key(txn.isin, txn.cusip, txn.symbol, txn.security_name)
    return txn_key == sec_key


def _calendar_days_apart(a: date, b: date) -> int:
    return abs((a - b).days)


def last_posted(snapshot: AvSnapshot, account_suffix: str, export: str) -> date | None:
    return snapshot.last_posted_date.get(f"{account_suffix}:{export}")


def _tolerance_business_days(
    module: AvModule,
    overrides: dict[str, int] | None,
) -> int:
    if not overrides:
        overrides = {"default": 3, "he": 5, "bc": 5}
    key = module.value
    if key in overrides:
        return overrides[key]
    return overrides.get("default", 3)


def classify_pipeline_row(
    row: dict[str, str],
    *,
    snapshot: AvSnapshot,
    tolerance_business_days: dict[str, int] | None = None,
) -> ReconcileClass:
    export = row.get("export", "")
    suffix, module, dt, amt, sec, _typ = _pipeline_to_fields(row, export)
    if dt is None or amt is None:
        return ReconcileClass.NOT_IN_AV

    cutoff = last_posted(snapshot, suffix, export)
    if cutoff is not None and dt > cutoff:
        return ReconcileClass.AFTER_CUTOFF

    tol_bd = _tolerance_business_days(module, tolerance_business_days)

    same_mod = [
        t
        for t in snapshot.transactions
        if t.module == module and account_suffix_from_txn(t) == suffix
    ]
    for txn in same_mod:
        if amt != _amount_norm(txn.amount):
            continue
        if not _txn_match_security(txn, sec):
            continue
        if business_days_apart(dt, txn.txn_date) <= tol_bd:
            return ReconcileClass.IN_AV_DATE_SHIFT

    for txn in snapshot.transactions:
        if txn.module == module:
            continue
        if account_suffix_from_txn(txn) != suffix:
            continue
        if amt != _amount_norm(txn.amount):
            continue
        if _calendar_days_apart(dt, txn.txn_date) <= 3:
            return ReconcileClass.IN_AV_OTHER_MODULE

    return ReconcileClass.NOT_IN_AV


def classify_missing_row(
    row: dict[str, str],
    *,
    snapshot: AvSnapshot,
) -> ReconcileClass:
    export = row.get("export", "")
    suffix, module, dt, amt, sec, typ = _pipeline_to_fields(row, export)
    if dt is None:
        return ReconcileClass.GOLDEN_NOT_IN_LIVE_AV

    for txn in snapshot.transactions:
        if txn.module != module or account_suffix_from_txn(txn) != suffix:
            continue
        if amt is not None and _amount_norm(txn.amount) != amt:
            continue
        if sec and not _txn_match_security(txn, sec):
            continue
        if dt == txn.txn_date or business_days_apart(dt, txn.txn_date) <= 3:
            return ReconcileClass.GOLDEN_IN_LIVE_AV
    return ReconcileClass.GOLDEN_NOT_IN_LIVE_AV