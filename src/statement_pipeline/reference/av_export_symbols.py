"""AV equity export Symbol resolution (snapshot → SecMaster → statement exchange)."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from statement_pipeline.av_snapshot.models import AvSnapshot
from statement_pipeline.reference.av_secmaster import AvSecurityMaster, _clean


@dataclass(frozen=True)
class AvExportSymbol:
    symbol: str
    source: str
    unresolved: bool = False


class SnapshotSymbolIndex:
    """Prior AV DE symbols keyed by ISIN/CUSIP on this client's snapshot."""

    def __init__(
        self,
        *,
        by_isin: dict[str, str],
        by_cusip: dict[str, str],
        by_symbol: dict[str, str],
    ) -> None:
        self._by_isin = by_isin
        self._by_cusip = by_cusip
        self._by_symbol = by_symbol

    def lookup(self, *, isin: str, cusip: str) -> str | None:
        if isin:
            hit = self._by_isin.get(_clean(isin))
            if hit:
                return hit
        if cusip:
            return self._by_cusip.get(_clean(cusip))
        return None

    def isin_for_symbol(self, symbol: str) -> str | None:
        key = symbol.strip().upper()
        if not key:
            return None
        return self._by_symbol.get(key)


def _symbol_from_txn_raw(raw: dict[str, object]) -> str | None:
    for key in ("Symbol", "Symbol *"):
        val = raw.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return None


def build_snapshot_symbol_index(snapshot: AvSnapshot | None) -> SnapshotSymbolIndex | None:
    if snapshot is None or not snapshot.transactions:
        return None
    isin_hist: dict[str, Counter[str]] = defaultdict(Counter)
    cusip_hist: dict[str, Counter[str]] = defaultdict(Counter)
    symbol_hist: dict[str, Counter[str]] = defaultdict(Counter)

    for txn in snapshot.transactions:
        if txn.module.value != "de":
            continue
        sym = txn.symbol or _symbol_from_txn_raw(txn.raw)
        if not sym:
            continue
        if txn.isin:
            isin_hist[_clean(txn.isin)][sym] += 1
            symbol_hist[sym.strip().upper()][_clean(txn.isin)] += 1
        if txn.cusip:
            cusip_hist[_clean(txn.cusip)][sym] += 1

    by_isin = {k: counter.most_common(1)[0][0] for k, counter in isin_hist.items()}
    by_cusip = {k: counter.most_common(1)[0][0] for k, counter in cusip_hist.items()}
    by_symbol = {k: counter.most_common(1)[0][0] for k, counter in symbol_hist.items()}
    return SnapshotSymbolIndex(by_isin=by_isin, by_cusip=by_cusip, by_symbol=by_symbol)


_STATEMENT_EXCHANGE_SYM_RE = re.compile(r"\b([A-Z0-9]{1,12}):[A-Z]{2}\b")


def statement_exchange_symbol(block: str) -> str:
    m = _STATEMENT_EXCHANGE_SYM_RE.search(block.upper())
    if m:
        return m.group(1)
    return ""


def resolve_av_equity_export_symbol(
    *,
    isin: str,
    cusip: str,
    description: str,
    secmaster: AvSecurityMaster | None,
    snapshot_symbols: SnapshotSymbolIndex | None,
    statement_block: str,
) -> AvExportSymbol:
    clean_i = _clean(isin)
    clean_c = _clean(cusip)
    if snapshot_symbols is not None:
        snap = snapshot_symbols.lookup(isin=clean_i, cusip=clean_c)
        if snap:
            return AvExportSymbol(snap, "av_snapshot", unresolved=False)

    if secmaster and clean_i and clean_i in secmaster.idx_i:
        recs = secmaster.idx_i[clean_i]
        if len(recs) == 1:
            rec = recs[0]
        elif "FOREIGN" in statement_block.upper():
            ootc = sorted(
                (r for r in recs if r.tick),
                key=lambda r: len(r.tick.strip()),
                reverse=True,
            )
            rec = ootc[0] if ootc else recs[0]
        else:
            from statement_pipeline.reference.av_secmaster import _pick

            rec = _pick(recs, description, "Common Stock")
        if rec.tick:
            return AvExportSymbol(rec.tick.strip(), "secmaster", unresolved=False)

    if secmaster and (clean_c or clean_i):
        match = secmaster.match_security(
            clean_c,
            clean_i,
            "",
            description,
            "Common Stock",
        )
        if match.av and match.av.tick:
            return AvExportSymbol(match.av.tick.strip(), "secmaster", unresolved=False)

    exch = statement_exchange_symbol(statement_block)
    if exch:
        return AvExportSymbol(exch, "statement_exchange", unresolved=True)

    return AvExportSymbol(
        "",
        "unresolved",
        unresolved=True,
    )