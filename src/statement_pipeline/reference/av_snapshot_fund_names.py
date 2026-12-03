"""Fund export names from AV snapshot transactions (client provenance, not golden)."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from statement_pipeline.av_snapshot.models import AvSnapshot, AvTransaction
from statement_pipeline.av_snapshot.row_map import _account_suffix
from statement_pipeline.reference.av_secmaster import _clean


def _fund_name_from_raw(raw: dict[str, object]) -> str | None:
    for key in ("Fund Name *", "Fund Name*", "Stock Name", "Security Name"):
        val = raw.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return None


class SnapshotFundNameIndex:
    """Lookup AV fund labels already used on this client's snapshot imports."""

    def __init__(
        self,
        *,
        by_isin: dict[str, str],
        by_cusip: dict[str, str],
        by_symbol: dict[str, str],
        by_suffix: dict[str, dict[str, int]],
    ) -> None:
        self._by_isin = by_isin
        self._by_cusip = by_cusip
        self._by_symbol = by_symbol
        self._by_suffix = by_suffix

    def lookup(
        self,
        *,
        account_suffix: str,
        isin: str,
        cusip: str,
        symbol: str,
        statement_hint: str,
    ) -> str | None:
        for raw_id, table in (
            (isin, self._by_isin),
            (cusip, self._by_cusip),
            (symbol, self._by_symbol),
        ):
            if raw_id:
                hit = table.get(_clean(raw_id))
                if hit:
                    return hit
        suffix = (account_suffix or "").strip()
        if not suffix:
            return None
        names = self._by_suffix.get(suffix)
        if not names:
            return None
        hint = statement_hint.upper()
        tokens = re.findall(r"[A-Z]{3,}", hint)
        best_name = None
        best_score = -1
        for name, count in names.items():
            upper = name.upper()
            score = count
            for tok in tokens:
                if tok in upper:
                    score += 1000
            if "BNY" in hint and "INSURED" in upper:
                score += 500
            if "DREY" in hint or "MONEY FUND" in hint:
                if "DREY" in upper or "TREASURY" in upper:
                    score += 500
            if score > best_score:
                best_score = score
                best_name = name
        if best_name is None:
            best_name = max(names.items(), key=lambda kv: kv[1])[0]
        return best_name


def build_snapshot_fund_name_index(snapshot: AvSnapshot | None) -> SnapshotFundNameIndex | None:
    if snapshot is None or not snapshot.transactions:
        return None
    by_isin: dict[str, str] = {}
    by_cusip: dict[str, str] = {}
    by_symbol: dict[str, str] = {}
    by_suffix: dict[str, Counter[str]] = defaultdict(Counter)

    def _record(txn: AvTransaction, name: str) -> None:
        if txn.isin:
            by_isin[_clean(txn.isin)] = name
        if txn.cusip:
            by_cusip[_clean(txn.cusip)] = name
        if txn.symbol:
            by_symbol[_clean(txn.symbol)] = name
        suf = _account_suffix(txn.account_number)
        if suf and name:
            by_suffix[suf][name] += 1

    for txn in snapshot.transactions:
        if txn.module.value not in ("he", "mf", "bc"):
            continue
        name = txn.security_name or _fund_name_from_raw(txn.raw)
        if not name:
            continue
        _record(txn, name)

    suffix_hist = {suf: dict(counter) for suf, counter in by_suffix.items()}
    return SnapshotFundNameIndex(
        by_isin=by_isin,
        by_cusip=by_cusip,
        by_symbol=by_symbol,
        by_suffix=suffix_hist,
    )