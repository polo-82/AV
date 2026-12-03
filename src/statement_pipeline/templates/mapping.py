"""Evaluate the declarative mapping DSL against canonical rows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date as Date
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel

from statement_pipeline.models import (
    ExtractionIssue,
    FundFlow,
    Holding,
    SourceRef,
    Statement,
    TaxLot,
    Txn,
)
from statement_pipeline.tax_lot_detail import TaxLotDetail
from statement_pipeline.templates.models import (
    ArithmeticOp,
    ArithmeticRule,
    ColumnDef,
    ColumnType,
    ConstRule,
    FieldRule,
    FormatRule,
    LookupOnMiss,
    LookupRule,
    MappingRule,
    RowSource,
    SheetDef,
    SheetFilter,
    SplitRule,
    TemplateDef,
    TemplateStatus,
    TodoRule,
    WhenCondition,
    WhenRule,
)

RowModel = Txn | Holding | TaxLot | TaxLotDetail | FundFlow


class MappingError(Exception):
    pass


class MappingContext:
    def __init__(
        self,
        statement: Statement,
        row: RowModel,
        template: TemplateDef,
        split_item: str | None = None,
        *,
        allow_todo_blank: bool = False,
        todo_issue_callback: list[ExtractionIssue] | None = None,
    ) -> None:
        self.statement = statement
        self.row = row
        self.template = template
        self.split_item = split_item
        self.allow_todo_blank = allow_todo_blank
        self._todo_issues = todo_issue_callback

    def with_split_item(self, item: str) -> MappingContext:
        return MappingContext(
            self.statement,
            self.row,
            self.template,
            split_item=item,
            allow_todo_blank=self.allow_todo_blank,
            todo_issue_callback=self._todo_issues,
        )

    def note_todo_column(self, reason: str) -> None:
        if self._todo_issues is None:
            return
        self._todo_issues.append(
            ExtractionIssue(
                code="unmapped_template_column",
                message=reason,
                source_ref=SourceRef(page=1, line_index=0, snippet=reason[:120]),
            )
        )

    def resolve_path(self, path: str) -> Any:
        if path == "split.item":
            if self.split_item is None:
                raise MappingError("split.item used outside split expansion")
            return self.split_item
        parts = path.split(".")
        if len(parts) < 2:
            raise MappingError(f"field path must be rooted (statement|txn|...): '{path}'")
        root_key, *rest = parts
        root = _root_object(self.row, self.statement, root_key)
        cur: object = root
        for part in rest:
            if isinstance(cur, BaseModel):
                if not hasattr(cur, part):
                    raise MappingError(f"field '{path}' not found at '{part}'")
                cur = getattr(cur, part)
            elif isinstance(cur, dict):
                if part not in cur:
                    raise MappingError(f"field '{path}' not found at '{part}'")
                cur = cur[part]
            else:
                raise MappingError(f"cannot traverse '{part}' on '{path}'")
        if isinstance(cur, Enum):
            return cur.value
        return cur


def _root_object(row: RowModel, statement: Statement, root: str) -> object:
    if root == "statement":
        return statement
    if root == "txn":
        if not isinstance(row, Txn):
            raise MappingError("txn path used on non-txn row")
        return row
    if root == "holding":
        if not isinstance(row, Holding):
            raise MappingError("holding path used on non-holding row")
        return row
    if root == "tax_lot":
        if not isinstance(row, TaxLot):
            raise MappingError("tax_lot path used on non-tax_lot row")
        return row
    if root == "fund_flow":
        if not isinstance(row, FundFlow):
            raise MappingError("fund_flow path used on non-fund_flow row")
        return row
    if root == "lot":
        if not isinstance(row, TaxLotDetail):
            raise MappingError("lot path used on non tax_lot_detail row")
        return row
    raise MappingError(f"unknown path root '{root}'")


def evaluate_rule(rule: MappingRule, ctx: MappingContext) -> Any:
    if isinstance(rule, FieldRule):
        return ctx.resolve_path(rule.path)
    if isinstance(rule, ConstRule):
        return rule.value
    if isinstance(rule, LookupRule):
        key_val = evaluate_rule(rule.key, ctx)
        key = str(key_val)
        table = ctx.template.reference_tables.get(rule.table, {})
        if key in table:
            return table[key]
        if rule.on_miss == LookupOnMiss.DEFAULT:
            return rule.default
        raise MappingError(f"lookup miss in table '{rule.table}' for key '{key}'")
    if isinstance(rule, FormatRule):
        values = [evaluate_rule(part, ctx) for part in rule.parts]
        return rule.pattern.format(*values)
    if isinstance(rule, ArithmeticRule):
        operands = [evaluate_rule(op, ctx) for op in rule.operands]
        if rule.op == ArithmeticOp.NEG:
            if len(operands) != 1:
                raise MappingError("neg requires exactly one operand")
            return -_to_decimal(operands[0])
        if rule.op == ArithmeticOp.ABS:
            if len(operands) != 1:
                raise MappingError("abs requires exactly one operand")
            return abs(_to_decimal(operands[0]))
        if rule.op == ArithmeticOp.SUM:
            total = Decimal("0")
            for op in operands:
                total += _to_decimal(op)
            return total
        raise MappingError(f"unknown arithmetic op '{rule.op}'")
    if isinstance(rule, WhenRule):
        return _evaluate_when(rule, ctx)
    if isinstance(rule, SplitRule):
        raise MappingError("split rule must be used as a column mapping on the sheet")
    if isinstance(rule, TodoRule):
        if ctx.allow_todo_blank:
            ctx.note_todo_column(rule.reason)
            return ""
        raise MappingError(f"unmapped column (TODO): {rule.reason}")
    raise MappingError(f"unsupported rule kind: {rule!r}")


def _evaluate_when(rule: WhenRule, ctx: MappingContext) -> Any:
    for cond in rule.conditions:
        if _condition_matches(cond, ctx):
            return evaluate_rule(cond.then, ctx)
    if rule.default is not None:
        return evaluate_rule(rule.default, ctx)
    raise MappingError("no when condition matched and no default rule")


def _condition_matches(cond: WhenCondition, ctx: MappingContext) -> bool:
    actual = str(ctx.resolve_path(cond.field))
    if cond.equals is not None:
        return actual == cond.equals
    return actual in cond.in_values


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _filter_matches(filter_spec: SheetFilter, ctx: MappingContext) -> bool:
    actual = str(ctx.resolve_path(filter_spec.field))
    if filter_spec.equals is not None:
        return actual == filter_spec.equals
    return actual in filter_spec.in_values


def iter_source_rows(
    statement: Statement,
    sheet: SheetDef,
    template: TemplateDef,
) -> list[RowModel]:
    if sheet.row_source == RowSource.TXNS:
        rows: list[RowModel] = list(statement.pages.txns)
    elif sheet.row_source == RowSource.HOLDINGS:
        rows = list(statement.pages.holdings)
    elif sheet.row_source == RowSource.TAX_LOTS:
        rows = list(statement.pages.tax_lots)
    elif sheet.row_source == RowSource.TAX_LOT_DETAILS:
        rows = list(statement.pages.tax_lot_details)
    else:
        rows = list(statement.pages.fund_flows)
    if sheet.filter is None:
        return rows
    kept: list[RowModel] = []
    for row in rows:
        ctx = MappingContext(statement, row, template)
        if _filter_matches(sheet.filter, ctx):
            kept.append(row)
    return kept


def coerce_column_value(
    col: ColumnDef,
    raw: Any,
    *,
    allow_draft_blank: bool = False,
    note_issue: Callable[[str], None] | None = None,
) -> str | Decimal | Date | None:
    if raw is None or raw == "":
        if col.required:
            if allow_draft_blank and note_issue is not None:
                note_issue(f"required column '{col.name}' is empty")
                return ""
            raise MappingError(f"required column '{col.name}' is empty")
        return None
    if col.type == ColumnType.STRING:
        val: str | Decimal | Date = str(raw)
    elif col.type == ColumnType.DECIMAL:
        val = _to_decimal(raw)
        if col.format == "0.00":
            val = val.quantize(Decimal("0.01"))
        elif col.format == "full":
            val = val.normalize()
    elif col.type == ColumnType.DATE:
        parsed = raw if isinstance(raw, Date) else Date.fromisoformat(str(raw))
        val = parsed.strftime(col.format) if col.format else parsed
    elif col.type == ColumnType.ENUM:
        val = str(raw)
        if col.allowed_values and val not in col.allowed_values:
            raise MappingError(f"value '{val}' not allowed for column '{col.name}'")
    else:
        val = str(raw)
    return val


def map_sheet_rows(
    statement: Statement,
    template: TemplateDef,
    sheet: SheetDef,
) -> list[dict[str, str | Decimal | Date | None]]:
    output: list[dict[str, str | Decimal | Date | None]] = []
    split_col = next((c for c in sheet.columns if isinstance(c.mapping, SplitRule)), None)
    allow_todo_blank = template.status != TemplateStatus.PUBLISHED
    todo_issues: list[ExtractionIssue] = []
    for row in iter_source_rows(statement, sheet, template):
        ctx = MappingContext(
            statement,
            row,
            template,
            allow_todo_blank=allow_todo_blank,
            todo_issue_callback=todo_issues,
        )
        output.extend(_map_single_row(sheet, ctx, split_col))
    if todo_issues:
        statement.pages.issues.extend(todo_issues)
    return output


def _map_single_row(
    sheet: SheetDef,
    ctx: MappingContext,
    split_col: ColumnDef | None,
) -> list[dict[str, str | Decimal | Date | None]]:
    if split_col is None:
        return [_evaluate_row(sheet, ctx)]

    rule = split_col.mapping
    assert isinstance(rule, SplitRule)
    items = evaluate_rule(rule.items, ctx)
    if not isinstance(items, list):
        raise MappingError("split items rule must resolve to a list")
    rows: list[dict[str, str | Decimal | Date | None]] = []
    for item in items:
        child = ctx.with_split_item(str(item))
        row_values = _evaluate_row(sheet, child, split_col=split_col, split_rule=rule)
        rows.append(row_values)
    return rows


def _evaluate_row(
    sheet: SheetDef,
    ctx: MappingContext,
    split_col: ColumnDef | None = None,
    split_rule: SplitRule | None = None,
) -> dict[str, str | Decimal | Date | None]:
    values: dict[str, str | Decimal | Date | None] = {}
    for col in sheet.columns:
        if split_col is not None and col is split_col and split_rule is not None:
            raw = evaluate_rule(split_rule.row, ctx)
        else:
            raw = evaluate_rule(col.mapping, ctx)
        values[col.name] = coerce_column_value(
            col,
            raw,
            allow_draft_blank=ctx.allow_todo_blank,
            note_issue=ctx.note_todo_column if ctx.allow_todo_blank else None,
        )
    return values


@dataclass(frozen=True)
class MappingCoverage:
    mapped: int
    todo: int
    total: int


def count_mapping_coverage(template: TemplateDef) -> MappingCoverage:
    mapped = 0
    todo = 0
    for sheet in template.sheets:
        for col in sheet.columns:
            if isinstance(col.mapping, TodoRule):
                todo += 1
            else:
                mapped += 1
    total = mapped + todo
    return MappingCoverage(mapped=mapped, todo=todo, total=total)


def map_statement(
    template: TemplateDef, statement: Statement
) -> dict[str, list[dict[str, str | Decimal | Date | None]]]:
    if template.applies_to.statement_type != statement.statement_type:
        msg = (
            f"template applies_to {template.applies_to.statement_type.value} "
            f"but statement is {statement.statement_type.value}"
        )
        raise MappingError(msg)
    return {sheet.name: map_sheet_rows(statement, template, sheet) for sheet in template.sheets}