"""AV export names from SecMaster (+ overlay); statement text is lookup key only."""

from __future__ import annotations

from dataclasses import dataclass

from statement_pipeline.clients.models import ClientAccount
from statement_pipeline.reference.av_secmaster import AvSecurityMaster, _clean
from statement_pipeline.reference.av_snapshot_fund_names import SnapshotFundNameIndex
from statement_pipeline.reference.lookup_overlay import LookupOverlayRow


@dataclass(frozen=True)
class AvExportName:
    name: str
    fund_house: str
    unresolved: bool = False
    note: str = ""
    source: str = ""


def _overlay_av_name(
    overlay: dict[str, LookupOverlayRow],
    *,
    isin: str,
    cusip: str,
    symbol: str,
    lookup_description: str,
) -> str | None:
    keys: list[str] = []
    if isin:
        keys.append(f"isin:{_clean(isin)}")
    if cusip:
        keys.append(f"cusip:{_clean(cusip)}")
    if symbol:
        keys.append(f"sym:{_clean(symbol)}")
    keys.append(f"desc:{lookup_description[:120].upper()}")
    for key in keys:
        row = overlay.get(key)
        if row and row.found and row.av_name.strip():
            return row.av_name.strip()
    return None


def _best_sweep_lookup_description(acct: ClientAccount, statement_hint: str) -> str:
    hint = statement_hint.strip()
    sweep_cfg = acct.unitized_sweep
    names: list[str] = []
    if sweep_cfg and sweep_cfg.sweep_names:
        names.extend(sweep_cfg.sweep_names)
    mm = acct.money_market_fund
    if mm and mm.scheme_name:
        names.append(mm.scheme_name)
    if acct.unitized_fund_house:
        names.append(acct.unitized_fund_house)
    if acct.unitized_fund_name:
        names.append(acct.unitized_fund_name)
    if hint:
        names.append(hint)
    if not names:
        return hint[:120]
    upper_hint = hint.upper()
    best = names[0]
    best_score = -1
    for candidate in names:
        cand = candidate.strip()
        if not cand:
            continue
        score = 0
        if cand.upper() in upper_hint or upper_hint in cand.upper():
            score += 1000 + len(cand)
        else:
            score = len(cand)
        if score > best_score:
            best_score = score
            best = cand
    return best[:120]


def resolve_unitized_fund_export_name(
    secmaster: AvSecurityMaster | None,
    overlay: dict[str, LookupOverlayRow],
    *,
    acct: ClientAccount,
    statement_hint: str,
    snapshot_names: SnapshotFundNameIndex | None = None,
) -> AvExportName:
    lookup = _best_sweep_lookup_description(acct, statement_hint)
    mm = acct.money_market_fund
    isin = (mm.isin if mm else "") or ""
    cusip = (mm.cusip if mm else "") or ""
    symbol = (mm.symbol if mm else "") or ""

    if snapshot_names is not None:
        snap_name = snapshot_names.lookup(
            account_suffix=acct.account_suffix or "",
            isin=isin,
            cusip=cusip,
            symbol=symbol,
            statement_hint=lookup,
        )
        if snap_name:
            return AvExportName(
                name=snap_name,
                fund_house=snap_name,
                source="av_snapshot",
            )

    overlay_name = _overlay_av_name(
        overlay, isin=isin, cusip=cusip, symbol=symbol, lookup_description=lookup
    )
    if overlay_name:
        return AvExportName(name=overlay_name, fund_house=overlay_name, source="overlay")

    if secmaster:
        category = "Money Market Fund" if mm else "MutualFunds"
        match = secmaster.match_security(cusip, isin, symbol, lookup, category)
        if match.av and match.av.name.strip():
            name = match.av.name.strip()
            return AvExportName(
                name=name, fund_house=name, note=match.method_note, source="secmaster"
            )

    # FDIC / BNY unitized products are often absent from SecMaster; keep config label and flag.
    fallback = acct.unitized_fund_name or acct.unitized_fund_house or lookup[:80]
    if fallback:
        return AvExportName(
            name=fallback,
            fund_house=acct.unitized_fund_house or fallback,
            unresolved=not (isin or cusip),
            note="not_in_av_secmaster" if not (isin or cusip) else "secmaster_miss",
            source="unresolved",
        )
    return AvExportName(
        name=lookup[:80] or "UNKNOWN",
        fund_house=lookup[:80] or "UNKNOWN",
        unresolved=True,
        note="no_unitized_fund_reference",
        source="unresolved",
    )