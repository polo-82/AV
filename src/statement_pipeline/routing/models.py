"""Activity routing configuration models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ActivityPattern(BaseModel):
    model_config = ConfigDict(extra="forbid")
    activity_class: str
    match_any: list[str] = Field(default_factory=list)


class ActivityRoutingTable(BaseModel):
    model_config = ConfigDict(extra="forbid")
    routes: dict[str, str]
    patterns: list[ActivityPattern] = Field(default_factory=list)

    def route_for(self, activity_class: str) -> str:
        if activity_class in self.routes:
            return self.routes[activity_class]
        return self.routes.get("unclassified_cash", "")

    def exports_to_bc_ledger(self, activity_class: str) -> bool:
        template = self.route_for(activity_class)
        return template == "av_bank_cash_ledger"

    def classify_description(self, description: str) -> str:
        upper = description.upper()
        for pattern in self.patterns:
            if any(token.upper() in upper for token in pattern.match_any):
                return pattern.activity_class
        return "unclassified_cash"