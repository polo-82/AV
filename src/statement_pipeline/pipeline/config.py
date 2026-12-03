"""Pipeline settings on client config."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_EXPORTS: dict[str, str] = {
    "bc": "av_bank_cash_ledger",
    "de": "av_direct_equity_txn",
    "he": "av_unitized_fund",
    "mf": "av_mutualfund_txn",
}


class PipelineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exports: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_EXPORTS))
    # Optional input subdirectory → account_key overrides (default: subdir name if account exists).
    input_subdirs: dict[str, str] = Field(default_factory=dict)

    def template_for(self, slug: str) -> str:
        tpl = self.exports.get(slug)
        if not tpl:
            msg = f"no pipeline export template for slug {slug!r}"
            raise KeyError(msg)
        return tpl