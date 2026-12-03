"""Enriched custodian tax-lot row for tax_lot statements and template export."""

from __future__ import annotations

from datetime import date as Date
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator


class TaxLotDetail(BaseModel):
    source_file: str
    source_row: int
    account: str
    sub_acct: str
    account_name: str
    as_of_date: Date
    security_id: str = Field(description="Security ID (CUSIP/Key)")
    sedol: str = ""
    isin: str = ""
    ticker: str = ""
    description: str = ""
    category: str = ""
    asset_class: str = ""
    sub_class: str = ""
    industry_code: str = ""
    base_ccy: str = ""
    local_ccy: str = ""
    price_date: Date | None = None
    price_base: Decimal = Decimal("0")
    price_local: Decimal = Decimal("0")
    fx_rate: Decimal = Decimal("0")
    location: str = ""
    trade_date: Date | None = None
    settle_date: Date | None = None
    quantity: Decimal = Decimal("0")
    cost_base: Decimal = Decimal("0")
    cost_local: Decimal = Decimal("0")
    market_value_base: Decimal = Decimal("0")
    market_value_local: Decimal = Decimal("0")
    st_unreal_gl_base: Decimal = Decimal("0")
    st_unreal_gl_local: Decimal = Decimal("0")
    lt_unreal_gl_base: Decimal = Decimal("0")
    lt_unreal_gl_local: Decimal = Decimal("0")
    unreal_gl_total_base: Decimal = Decimal("0")
    unreal_gl_total_local: Decimal = Decimal("0")
    gl_diff_base: Decimal = Decimal("0")
    gl_diff_local: Decimal = Decimal("0")
    unit_cost_base: Decimal = Decimal("0")
    unit_cost_local: Decimal = Decimal("0")
    alt_cost_f53_base: Decimal = Decimal("0")
    alt_cost_f54_local: Decimal = Decimal("0")
    amt_f43: Decimal = Decimal("0")
    amt_f44: Decimal = Decimal("0")
    f42_date: Date | None = None
    f45_flag: str = ""
    f47_code: str = ""
    f48_qty_like: Decimal = Decimal("0")
    f49_uc: str = ""
    f55_flag: str = ""
    f57_related_id: str = ""
    av_status: str = ""
    av_match_method: str = ""
    av_file: str | None = None
    av_row: int | None = None
    av_name: str | None = None
    notes: str = ""

    @field_validator(
        "price_base",
        "price_local",
        "fx_rate",
        "quantity",
        "cost_base",
        "cost_local",
        "market_value_base",
        "market_value_local",
        "st_unreal_gl_base",
        "st_unreal_gl_local",
        "lt_unreal_gl_base",
        "lt_unreal_gl_local",
        "unreal_gl_total_base",
        "unreal_gl_total_local",
        "gl_diff_base",
        "gl_diff_local",
        "unit_cost_base",
        "unit_cost_local",
        "alt_cost_f53_base",
        "alt_cost_f54_local",
        "amt_f43",
        "amt_f44",
        "f48_qty_like",
        mode="before",
    )
    @classmethod
    def coerce_decimal(cls, v: object) -> Decimal:
        if isinstance(v, Decimal):
            return v
        if v is None:
            return Decimal("0")
        return Decimal(str(v))