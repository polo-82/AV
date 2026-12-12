"""Pydantic models for AV live snapshot rows."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AvModule(StrEnum):
    DE = "de"
    MF = "mf"
    HE = "he"
    PMS = "pms"
    BC = "bc"


class AvTransaction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    module: AvModule
    entity: str | None = None
    account_name: str | None = None
    account_number: str | None = None
    security_name: str | None = None
    isin: str | None = None
    cusip: str | None = None
    symbol: str | None = None
    txn_type: str | None = None
    txn_date: date
    quantity: Decimal | None = None
    price: Decimal | None = None
    amount: Decimal
    notes: str | None = None
    transaction_id: str | None = None
    source_file: str
    row_hash: str
    raw: dict[str, object] = Field(default_factory=dict)


class AvSnapshotFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: str
    sha256: str
    module: AvModule
    sheet: str
    row_count: int


class AvSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: str
    entity: str
    entities: list[str] = Field(default_factory=list)
    captured_at: datetime
    snapshot_date: str
    last_posted_date: dict[str, date]
    files: list[AvSnapshotFile]
    transactions: list[AvTransaction]
    duplicate_rows_skipped: int = 0
    module: Literal["av_snapshot"] = "av_snapshot"
    version: Literal[1] = 1

    @model_validator(mode="after")
    def _entities_backfill(self) -> AvSnapshot:
        if not self.entities and self.entity:
            self.entities = [self.entity]
        return self