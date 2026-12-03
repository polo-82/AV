"""Client configuration models (data only; no golden paths)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from statement_pipeline.clients.av_snapshot_config import AvSnapshotSettings
from statement_pipeline.models import AVExportContext
from statement_pipeline.pipeline.config import PipelineConfig
from statement_pipeline.routing.classifier import ActivityRouter
from statement_pipeline.routing.load import load_activity_routing
from statement_pipeline.routing.models import ActivityPattern


class ClientEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    entity_id: str
    pan_number: str


class ClientDefaults(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ledger_account_name: str = "Suspense Account"
    ledger_account_number: str = "xxxxxxx"
    status: str = "C : Cleared"
    income_flag: str = "NO"
    position_type: str = "Long"
    currency_pair: str = "USD : USD"
    exchange: str = "NYSE"
    custom_fx_rate: str = "0"
    final_transaction_amount: str = "0"
    managed_fund_payee_bank_type: str = ""
    managed_fund_payee_bank_account_name: str = ""
    managed_fund_payee_bank_account_number: str = ""
    managed_fund_account_number_masked: str = "xxxx"


class ClientAccountAlias(BaseModel):
    model_config = ConfigDict(extra="forbid")
    export_account_label: str
    custody_institution: str
    custody_last4: str


class ActivityRoutingOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")
    routes: dict[str, str] | None = None
    patterns: list[ActivityPattern] | None = None


class ComparisonCutoffByAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    de: str | None = None
    he: str | None = None
    bc: str | None = None
    mf: str | None = None


class ComparisonConfig(BaseModel):
    """Golden compare policy (cutoffs, tolerances, dividend notes)."""

    model_config = ConfigDict(extra="forbid")
    cutoff: dict[str, ComparisonCutoffByAccount] = Field(default_factory=dict)
    he_date_tolerance_business_days: int = 5
    # Documented: AV DE dividend payout uses Net Amount as the cash received (gross on stmt).
    de_dividend_foreign_amount_basis: str = "statement_gross_matches_av_net_column"


class ReviewExplainedVarianceRule(BaseModel):
    """Named reason persisted unexplained cash tie-out variance may stay informational."""

    model_config = ConfigDict(extra="forbid")
    description: str


class ReviewTieOutConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tolerance: Decimal = Decimal("0.01")
    explained: dict[str, ReviewExplainedVarianceRule] = Field(default_factory=dict)


class ReviewConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tie_out: ReviewTieOutConfig = Field(default_factory=ReviewTieOutConfig)


class UnitizedOpeningBalanceConfig(BaseModel):
    """Optional auto-emit sweep opening balances from statement detail."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    contribution_date_rule: Literal["period_start", "prior_period_end"] = "period_start"


class FdicInterestDateRules(BaseModel):
    """Post FDIC sweep interest using statement activity dates (not month-specific overrides)."""

    model_config = ConfigDict(extra="forbid")
    cash_interest_bc: Literal["activity_date", "period_start"] = "activity_date"
    interest_reinvest_he: Literal["activity_date", "period_start"] = "activity_date"


class FdicInterestDateOverride(BaseModel):
    """Statement-period FDIC interest posting override (data-only, not code branches)."""

    model_config = ConfigDict(extra="forbid")
    statement_period_start: date
    statement_period_end: date
    bc_date: date
    he_date: date
    reason: str


class MoneyMarketFundConfig(BaseModel):
    """Pershing sweep MMF identifiers for av_mutualfund_txn (LKH constants in client config)."""

    model_config = ConfigDict(extra="forbid")
    scheme_name: str | None = None
    symbol: str | None = None
    isin: str | None = None
    cusip: str | None = None
    product_code: str | None = None


class UnitizedSweepConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Names/symbols of the statement sweep vehicle; MMF detail matching these → he not mf.
    sweep_names: list[str] = Field(default_factory=list)
    parse_statement_detail: bool = False
    opening_balance: UnitizedOpeningBalanceConfig = Field(
        default_factory=UnitizedOpeningBalanceConfig
    )
    fdic_interest_dates: FdicInterestDateRules = Field(default_factory=FdicInterestDateRules)
    interest_date_overrides: list[FdicInterestDateOverride] = Field(default_factory=list)


class DeTransactionDateRule(BaseModel):
    """Which statement date column golden DE expects (derived from golden vs statement)."""

    model_config = ConfigDict(extra="forbid")

    # Pershing activity col 1 = Process/Settlement Date; col 2 = Trade/Transaction Date.
    buy: Literal["trade_date", "process_settlement_date"] = "trade_date"
    buy_average_unit_price: Literal["trade_date", "process_settlement_date"] = (
        "process_settlement_date"
    )
    sell_usd: Literal["trade_date", "process_settlement_date"] = "process_settlement_date"
    sell_usd_average_unit_price: Literal["trade_date", "process_settlement_date"] = (
        "trade_date"
    )
    dividend: Literal["process_date", "pay_date"] = "process_date"
    dividend_period_end_window_business_days: int = Field(
        0,
        ge=0,
        le=31,
        description=(
            "When >0 and process falls within this many business days of "
            "statement period_end, use last weekday on or before period_end."
        ),
    )


class ClientAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    institution: str
    account_suffix: str
    statement_type: str
    account_display_name: str
    account_number_masked: str
    depository_name: str = ""
    payee_bank_type: str = ""
    payee_bank_account_name: str = ""
    payee_bank_account_number: str = ""
    ledger_account_name: str | None = None
    ledger_account_number: str | None = None
    unitized_fund_house: str | None = None
    unitized_fund_name: str | None = None
    money_market_fund: MoneyMarketFundConfig | None = None
    unitized_sweep: UnitizedSweepConfig | None = None
    de_transaction_date: DeTransactionDateRule | None = None
    # Pershing OCR / tie-out preferences (set in private client config, not in public samples).
    tie_out_bc_canonical_modes: list[str] | None = None
    ocr_fdic_sweep_interest: bool = False
    ocr_foreign_tax_cash_activity: bool = False
    management_fee_ledger_account_key: str | None = None


class ClientConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str
    entity: ClientEntity
    defaults: ClientDefaults
    reference_inputs: dict[str, str] = Field(default_factory=dict)
    golden_exclude_account_suffixes: list[str] = Field(default_factory=list)
    account_aliases: list[ClientAccountAlias] = Field(default_factory=list)
    activity_routing: ActivityRoutingOverride | None = None
    comparison: ComparisonConfig | None = None
    av_snapshot: AvSnapshotSettings | None = None
    pipeline: PipelineConfig | None = None
    review: ReviewConfig | None = None
    accounts: dict[str, ClientAccount]

    def golden_exclude_suffixes(self) -> frozenset[str]:
        return frozenset(self.golden_exclude_account_suffixes)

    def repo_root(self) -> Path:
        return Path(__file__).resolve().parents[3]

    def av_secmaster_dir(self) -> Path:
        rel = self.reference_inputs.get("av_secmaster_dir", "")
        return self.repo_root() / rel

    def activity_router(self) -> ActivityRouter:
        override = (
            self.activity_routing.model_dump(exclude_none=True) if self.activity_routing else None
        )
        return ActivityRouter(load_activity_routing(override))

    def export_context(self, account_key: str) -> AVExportContext:
        acct = self.accounts[account_key]
        d = self.defaults
        ledger_name = acct.ledger_account_name or d.ledger_account_name
        ledger_no = acct.ledger_account_number or d.ledger_account_number
        return AVExportContext(
            entity_name=self.entity.name,
            entity_id=self.entity.entity_id,
            pan_number=self.entity.pan_number,
            account_display_name=acct.account_display_name,
            account_number_masked=acct.account_number_masked,
            ledger_account_name=ledger_name,
            ledger_account_number=ledger_no,
            depository_name=acct.depository_name or acct.account_display_name,
            payee_bank_type=acct.payee_bank_type,
            payee_bank_account_name=acct.payee_bank_account_name,
            payee_bank_account_number=acct.payee_bank_account_number,
            managed_fund_payee_bank_type=d.managed_fund_payee_bank_type,
            managed_fund_payee_bank_account_name=d.managed_fund_payee_bank_account_name,
            managed_fund_payee_bank_account_number=d.managed_fund_payee_bank_account_number,
            managed_fund_account_number_masked=d.managed_fund_account_number_masked,
            exchange=d.exchange,
            position_type=d.position_type,
            status=d.status,
            income_flag=d.income_flag,
            currency_pair=d.currency_pair,
        )