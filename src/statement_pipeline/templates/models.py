"""Template definition and mapping DSL types."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from statement_pipeline.models import StatementType


class TemplateStatus(StrEnum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    PUBLISHED = "published"
    RETIRED = "retired"


class ColumnType(StrEnum):
    STRING = "string"
    DECIMAL = "decimal"
    DATE = "date"
    ENUM = "enum"


class RowSource(StrEnum):
    TXNS = "txns"
    HOLDINGS = "holdings"
    TAX_LOTS = "tax_lots"
    TAX_LOT_DETAILS = "tax_lot_details"
    FUND_FLOWS = "fund_flows"


class LookupOnMiss(StrEnum):
    ERROR = "error"
    DEFAULT = "default"


class FieldRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["field"] = "field"
    path: str


class ConstRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["const"] = "const"
    value: str | int | float | bool | list[str]


class LookupRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["lookup"] = "lookup"
    table: str
    key: MappingRule
    on_miss: LookupOnMiss = LookupOnMiss.ERROR
    default: str | None = None

    @model_validator(mode="after")
    def default_when_needed(self) -> LookupRule:
        if self.on_miss == LookupOnMiss.DEFAULT and self.default is None:
            msg = "lookup with on_miss=default requires default value"
            raise ValueError(msg)
        return self


class FormatRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["format"] = "format"
    pattern: str
    parts: list[MappingRule]


class ArithmeticOp(StrEnum):
    NEG = "neg"
    ABS = "abs"
    SUM = "sum"


class ArithmeticRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["arithmetic"] = "arithmetic"
    op: ArithmeticOp
    operands: list[MappingRule]


class WhenCondition(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    field: str
    equals: str | None = None
    in_values: list[str] = Field(default_factory=list, alias="in")
    then: MappingRule

    @model_validator(mode="after")
    def has_predicate(self) -> WhenCondition:
        if self.equals is None and not self.in_values:
            msg = "when condition requires equals or in"
            raise ValueError(msg)
        return self


class WhenRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["when"] = "when"
    conditions: list[WhenCondition]
    default: MappingRule | None = None


class SplitRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["split"] = "split"
    items: MappingRule
    row: MappingRule


class TodoRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["todo"] = "todo"
    reason: str


MappingRule = Annotated[
    FieldRule
    | ConstRule
    | LookupRule
    | FormatRule
    | ArithmeticRule
    | WhenRule
    | SplitRule
    | TodoRule,
    Field(discriminator="kind"),
]


# Resolve forward refs for recursive models
LookupRule.model_rebuild()
FormatRule.model_rebuild()
ArithmeticRule.model_rebuild()
WhenRule.model_rebuild()
WhenCondition.model_rebuild()
SplitRule.model_rebuild()


class ColumnDef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    type: ColumnType
    required: bool = True
    format: str | None = None
    allowed_values: list[str] | None = None
    mapping: MappingRule


class SheetFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    field: str
    equals: str | None = None
    in_values: list[str] = Field(default_factory=list, alias="in")

    @model_validator(mode="after")
    def has_predicate(self) -> SheetFilter:
        if self.equals is None and not self.in_values:
            msg = "sheet filter requires equals or in"
            raise ValueError(msg)
        return self


class SheetDef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    columns: list[ColumnDef]
    row_source: RowSource
    filter: SheetFilter | None = None


class AppliesTo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    statement_type: StatementType
    module: str | None = None


class TemplateDef(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    name: str
    pack: str
    version: str
    status: TemplateStatus
    approved_by: str | None = None
    approved_at: datetime | None = None
    applies_to: AppliesTo
    reference_tables: dict[str, dict[str, str]] = Field(default_factory=dict)
    sheets: list[SheetDef]
    imported_from: str | None = None
    imported_at: datetime | None = None
    imported_sha256: str | None = None