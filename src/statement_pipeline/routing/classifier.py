"""Classify statement lines into activity classes and export routes."""

from __future__ import annotations

from statement_pipeline.routing.models import ActivityRoutingTable

# Fixed activity classes for structured Pershing activity rows.
PUBLIC_EQUITY = "public_equity"
HEDGE_FUND = "hedge_fund"
MONEY_MARKET_FUND = "money_market_fund"


class ActivityRouter:
    def __init__(self, table: ActivityRoutingTable) -> None:
        self._table = table

    @property
    def table(self) -> ActivityRoutingTable:
        return self._table

    def classify_cash_line(self, description: str) -> str:
        return classify_cash_line(description, self._table)

    def export_route(self, activity_class: str) -> str:
        return self._table.route_for(activity_class)

    def exports_to_bc_ledger(self, activity_class: str) -> bool:
        return self._table.exports_to_bc_ledger(activity_class)

    def classify_trade(self) -> str:
        return PUBLIC_EQUITY

    def classify_dividend(self, description: str) -> str:
        upper = description.upper()
        if any(x in upper for x in ("MONEY MARKET", "MONEY MKT")):
            return MONEY_MARKET_FUND
        return PUBLIC_EQUITY


def classify_cash_line(description: str, table: ActivityRoutingTable) -> str:
    return table.classify_description(description)