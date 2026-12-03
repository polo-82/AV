"""Classify SecMaster snapshot matches for reporting (snapshot vs overlay)."""

from __future__ import annotations

from dataclasses import dataclass

from statement_pipeline.reference.av_secmaster import AvSecurityMaster, MatchResult, _clean
from statement_pipeline.reference.lookup_overlay import LookupOverlayRow


@dataclass(frozen=True)
class SnapshotMatchAssessment:
    include_in_report: bool
    snapshot_status: str
    match: MatchResult | None
    isin_candidate_count: int


def assess_snapshot_match(
    secmaster: AvSecurityMaster,
    *,
    cusip: str,
    isin: str,
    symbol: str,
    description: str,
    category: str = "Common Stock",
) -> SnapshotMatchAssessment:
    isin_c = _clean(isin)
    cusip_c = _clean(cusip)
    tick = _clean(symbol)

    if isin_c and isin_c in secmaster.idx_i:
        candidates = secmaster.idx_i[isin_c]
        if len(candidates) == 1:
            match = MatchResult(
                status="Matched by ISIN",
                method_note="",
                av=candidates[0],
            )
            return SnapshotMatchAssessment(
                include_in_report=False,
                snapshot_status="matched_isin",
                match=match,
                isin_candidate_count=1,
            )
        match = MatchResult(
            status="Matched by ISIN",
            method_note=f"{len(candidates)} AV candidates; best name chosen",
            av=candidates[0],
        )
        return SnapshotMatchAssessment(
            include_in_report=True,
            snapshot_status="fuzzy_name",
            match=match,
            isin_candidate_count=len(candidates),
        )

    result = secmaster.match_security(cusip_c, isin_c, tick, description, category)
    if result.av is None:
        return SnapshotMatchAssessment(
            include_in_report=True,
            snapshot_status="not_in_snapshot",
            match=result,
            isin_candidate_count=0,
        )
    note = (result.method_note or "").lower()
    if result.status == "Weak ticker-only" or "best name chosen" in note:
        return SnapshotMatchAssessment(
            include_in_report=True,
            snapshot_status="fuzzy_name",
            match=result,
            isin_candidate_count=0,
        )
    return SnapshotMatchAssessment(
        include_in_report=False,
        snapshot_status="matched_snapshot",
        match=result,
        isin_candidate_count=0,
    )


def overlay_status_for_key(
    overlay_rows: dict[str, LookupOverlayRow],
    *,
    cusip: str,
    isin: str,
    symbol: str,
    statement_description: str,
) -> str | None:
    if isin and f"isin:{_clean(isin)}" in overlay_rows:
        row = overlay_rows[f"isin:{_clean(isin)}"]
        return "overlay_found" if row.found else "overlay_not_found"
    if cusip and f"cusip:{_clean(cusip)}" in overlay_rows:
        row = overlay_rows[f"cusip:{_clean(cusip)}"]
        return "overlay_found" if row.found else "overlay_not_found"
    if symbol and f"sym:{_clean(symbol)}" in overlay_rows:
        row = overlay_rows[f"sym:{_clean(symbol)}"]
        return "overlay_found" if row.found else "overlay_not_found"
    desc_key = f"desc:{statement_description[:120].upper()}"
    if desc_key in overlay_rows:
        row = overlay_rows[desc_key]
        return "overlay_found" if row.found else "overlay_not_found"
    return None


def current_match_status(
    assessment: SnapshotMatchAssessment,
    overlay_rows: dict[str, LookupOverlayRow],
    *,
    cusip: str,
    isin: str,
    symbol: str,
    statement_description: str,
) -> str:
    base = assessment.snapshot_status
    overlay = overlay_status_for_key(
        overlay_rows,
        cusip=cusip,
        isin=isin,
        symbol=symbol,
        statement_description=statement_description,
    )
    if overlay is None:
        return base
    if base == "not_in_snapshot":
        return overlay
    if base == "fuzzy_name" and overlay:
        return f"{base};{overlay}"
    return base


def asset_class_label(
    route: str,
    *,
    av_kind: str | None,
) -> str:
    if av_kind == "MutualFunds":
        return "mutual_fund"
    if av_kind == "Bonds":
        return "fixed_income"
    if av_kind == "Equities":
        return "equity"
    if route == "av_mutualfund_txn":
        return "mutual_fund"
    return "equity"