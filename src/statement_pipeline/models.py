"""Canonical statement types."""

from __future__ import annotations

from datetime import date as Date
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

from statement_pipeline.tax_lot_detail import TaxLotDetail


class StatementType(StrEnum):
    BROKERAGE = "brokerage"
    BANK = "bank"
    PE = "pe"
    TAX_LOT = "tax_lot"


class TxnType(StrEnum):
    BUY = "buy"
    SELL = "sell"
    DIVIDEND = "dividend"
    INTEREST = "interest"
    FEE = "fee"
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    TRANSFER_IN = "transfer_in"
    TRANSFER_OUT = "transfer_out"
    CAPITAL_CALL = "capital_call"
    DISTRIBUTION = "distribution"
    OTHER = "other"


class FundFlowType(StrEnum):
    COMMITMENT = "commitment"
    CALL = "call"
    DISTRIBUTION = "distribution"
    NAV = "nav"


class SourceRef(BaseModel):
    page: int
    snippet: str | None = None
    line_index: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    from_ocr: bool = False
    ocr_confidence: float | None = None

    @property
    def low_confidence(self) -> bool:
        if not self.from_ocr:
            return False
        if self.ocr_confidence is None:
            return True
        return self.ocr_confidence < 60.0

    @field_validator("page")
    @classmethod
    def page_positive(cls, v: int) -> int:
        if v < 1:
            msg = "page must be >= 1"
            raise ValueError(msg)
        return v


class ExtractionIssue(BaseModel):
    code: str
    message: str
    source_ref: SourceRef


class SecurityRef(BaseModel):
    name: str
    cusip: str | None = None
    isin: str | None = None
    ticker: str | None = None
    symbol: str | None = None


class AVExportContext(BaseModel):
    """Static Asset Vantage entity / account fields reused on export rows."""

    entity_name: str = ""
    entity_id: str = ""
    pan_number: str = ""
    account_display_name: str = ""
    account_number_masked: str = ""
    ledger_account_name: str = "Suspense Account"
    ledger_account_number: str = "xxxxxxx"
    depository_name: str = ""
    payee_bank_type: str = ""
    payee_bank_account_name: str = ""
    payee_bank_account_number: str = ""
    managed_fund_payee_bank_type: str = ""
    managed_fund_payee_bank_account_name: str = ""
    managed_fund_payee_bank_account_number: str = ""
    managed_fund_account_number_masked: str = "xxxx"
    exchange: str = "NYSE"
    position_type: str = "Long"
    status: str = "C : Cleared"
    income_flag: str = "NO"
    custom_fx_rate: Decimal = Decimal("0")
    final_transaction_amount: Decimal = Decimal("0")
    currency_pair: str = "USD : USD"

    @field_validator("custom_fx_rate", "final_transaction_amount", mode="before")
    @classmethod
    def coerce_decimal(cls, v: object) -> Decimal:
        if v is None:
            return Decimal("0")
        if isinstance(v, Decimal):
            return v
        return Decimal(str(v))


class ReportedTotals(BaseModel):
    opening_balance: Decimal | None = None
    closing_balance: Decimal | None = None
    total_market_value: Decimal | None = None
    txn_type_totals: dict[str, Decimal] = Field(default_factory=dict)
    row_counts: dict[str, int] = Field(default_factory=dict)
    pending_export_by_template: dict[str, int] = Field(default_factory=dict)
    excel_format: str | None = None

    @field_validator(
        "opening_balance",
        "closing_balance",
        "total_market_value",
        mode="before",
    )
    @classmethod
    def coerce_decimal(cls, v: object) -> Decimal | None:
        if v is None:
            return None
        if isinstance(v, Decimal):
            return v
        return Decimal(str(v))

    @field_validator("txn_type_totals", mode="before")
    @classmethod
    def coerce_txn_totals(cls, v: object) -> dict[str, Decimal]:
        if not v:
            return {}
        if not isinstance(v, dict):
            msg = "txn_type_totals must be a mapping"
            raise ValueError(msg)
        out: dict[str, Decimal] = {}
        for k, val in v.items():
            out[str(k)] = val if isinstance(val, Decimal) else Decimal(str(val))
        return out


class Txn(BaseModel):
    date: Date
    settle_date: Date | None = None
    type: TxnType
    description: str
    security_ref: SecurityRef | None = None
    quantity: Decimal | None = None
    price: Decimal | None = None
    amount: Decimal
    currency: str
    route: str = "av_bank_cash_ledger"
    activity_class: str | None = None
    exchange: str | None = None
    final_transaction_amount: Decimal | None = None
    av_currency_pair: str | None = None
    av_account_name: str | None = None
    av_ledger_account_name: str | None = None
    av_ledger_account_number: str | None = None
    av_fund_house: str | None = None
    av_fund_name: str | None = None
    av_fund_name_source: str | None = None
    av_dp_client_account: str | None = None
    av_accrued_interest: Decimal | None = None
    av_dirty_price: Decimal | None = None
    source_ref: SourceRef

    @field_validator("amount", "quantity", "price", mode="before")
    @classmethod
    def coerce_decimal(cls, v: object) -> Decimal | None:
        if v is None:
            return None
        if isinstance(v, Decimal):
            return v
        return Decimal(str(v))


class Holding(BaseModel):
    security_ref: SecurityRef
    quantity: Decimal
    price: Decimal | None = None
    market_value: Decimal
    cost_basis: Decimal | None = None
    as_of: Date
    source_ref: SourceRef

    @field_validator("quantity", "price", "market_value", "cost_basis", mode="before")
    @classmethod
    def coerce_decimal(cls, v: object) -> Decimal | None:
        if v is None:
            return None
        if isinstance(v, Decimal):
            return v
        return Decimal(str(v))


class TaxLot(BaseModel):
    security_ref: SecurityRef
    acquired_date: Date
    quantity: Decimal
    cost_basis: Decimal
    source_ref: SourceRef

    @field_validator("quantity", "cost_basis", mode="before")
    @classmethod
    def coerce_decimal(cls, v: object) -> Decimal:
        if isinstance(v, Decimal):
            return v
        return Decimal(str(v))


class FundFlow(BaseModel):
    fund_ref: str
    flow_type: FundFlowType
    amount: Decimal
    date: Date
    notes: str = ""
    export_route: str = "av_pe_fund_txn_amount"
    fund_house: str | None = None
    currency: str = "USD"
    source_ref: SourceRef

    @field_validator("amount", mode="before")
    @classmethod
    def coerce_decimal(cls, v: object) -> Decimal:
        if isinstance(v, Decimal):
            return v
        return Decimal(str(v))


class StatementPages(BaseModel):
    txns: list[Txn] = Field(default_factory=list)
    issues: list[ExtractionIssue] = Field(default_factory=list)
    holdings: list[Holding] = Field(default_factory=list)
    tax_lots: list[TaxLot] = Field(default_factory=list)
    tax_lot_details: list[TaxLotDetail] = Field(default_factory=list)
    fund_flows: list[FundFlow] = Field(default_factory=list)


class Statement(BaseModel):
    id: str
    source_file: str
    source_sha256: str
    institution: str
    account_ref: str
    statement_type: StatementType
    period_start: Date
    period_end: Date
    currency: str
    export_context: AVExportContext = Field(default_factory=AVExportContext)
    reported_totals: ReportedTotals = Field(default_factory=ReportedTotals)
    pages: StatementPages = Field(default_factory=StatementPages)
    reference_as_of: dict[str, Date] = Field(default_factory=dict)


class RunStatus(StrEnum):
    OK = "ok"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"


class ValidationCheckResult(BaseModel):
    check_id: str
    passed: bool
    expected: str | None = None
    actual: str | None = None
    diff: str | None = None
    tolerance: Decimal = Decimal("0.00")
    source_refs: list[SourceRef] = Field(default_factory=list)
    message: str | None = None

    @field_validator("tolerance", mode="before")
    @classmethod
    def coerce_tolerance(cls, v: object) -> Decimal:
        if isinstance(v, Decimal):
            return v
        return Decimal(str(v))


class StageResult(BaseModel):
    stage: str
    status: RunStatus
    detail: str | None = None


class RunInput(BaseModel):
    source_file: str
    source_sha256: str
    statement_id: str
    template_id: str | None = None
    template_version: str | None = None
    output_file: str | None = None


class Run(BaseModel):
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    inputs: RunInput
    stage_results: list[StageResult] = Field(default_factory=list)
    validation_results: list[ValidationCheckResult] = Field(default_factory=list)
    status: RunStatus
    notes: list[str] = Field(default_factory=list)