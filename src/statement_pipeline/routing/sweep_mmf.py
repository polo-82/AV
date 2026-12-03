"""Sweep vehicle vs mutual-fund export precedence (LKH)."""

from __future__ import annotations

from typing import Literal

from statement_pipeline.clients.models import ClientAccount

MfDetailRoute = Literal["he", "mf"]


def _norm_tokens(acct: ClientAccount) -> frozenset[str]:
    tokens: set[str] = set()
    for raw in (
        acct.unitized_fund_name,
        acct.unitized_fund_house,
        acct.money_market_fund.scheme_name if acct.money_market_fund else None,
        acct.money_market_fund.symbol if acct.money_market_fund else None,
        acct.money_market_fund.isin if acct.money_market_fund else None,
    ):
        if raw:
            tokens.add(str(raw).strip().upper())
    return frozenset(tokens)


def mmf_detail_export_route(acct: ClientAccount) -> MfDetailRoute:
    """Pershing 'Money Market Fund Detail' section: he if vehicle is configured sweep, else mf."""
    sweep_cfg = acct.unitized_sweep
    if not sweep_cfg or not sweep_cfg.sweep_names:
        return "mf"
    account_tokens = _norm_tokens(acct)
    for name in sweep_cfg.sweep_names:
        needle = name.strip().upper()
        if not needle:
            continue
        if needle in account_tokens:
            return "he"
        if any(needle in tok or tok in needle for tok in account_tokens):
            return "he"
    return "mf"