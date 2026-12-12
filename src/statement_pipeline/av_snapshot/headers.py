"""Validate AV export headers against published import templates."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from statement_pipeline.av_snapshot.models import AvModule
from statement_pipeline.golden.dates import parse_row_date
from statement_pipeline.templates.models import ColumnType, SheetDef
from statement_pipeline.templates.registry import load_template

_MODULE_TEMPLATE: dict[AvModule, tuple[str, str]] = {
    AvModule.BC: ("av_bank_cash_ledger", "bc"),
    AvModule.DE: ("av_direct_equity_txn", "de"),
    AvModule.HE: ("av_unitized_fund", "he"),
    AvModule.MF: ("av_mutualfund_txn", "AV_Mutualfund"),
    AvModule.PMS: ("av_managed_fund", "managed_fund"),
}

# Columns present on live AV exports but not on the import template schema.
AV_EXPORT_AUDIT_HEADERS: frozenset[str] = frozenset(
    {
        "Created Date/Time",
        "Updated Date/Time",
        "Created By",
        "Updated By",
        "Position ID",
        "Lot ID",
        "Specific Lot",
        "Net Amount (Dirty)",
        "Stock Name",
    }
)


def _template_sheet(template_id: str, sheet_name: str) -> SheetDef:
    tpl = load_template(template_id, "1.0.0", allow_draft=True)
    return next(s for s in tpl.sheets if s.name == sheet_name)


def module_template(module: AvModule) -> tuple[str, str]:
    return _MODULE_TEMPLATE[module]


def expected_headers(module: AvModule) -> tuple[str, ...]:
    template_id, sheet_name = _MODULE_TEMPLATE[module]
    sheet = _template_sheet(template_id, sheet_name)
    return tuple(c.name for c in sheet.columns)


def _location(source_file: str, sheet: str | None) -> str:
    if sheet:
        return f"{source_file} sheet {sheet!r}"
    return source_file


def validate_headers(
    module: AvModule,
    file_headers: list[str],
    *,
    source_file: str,
    sheet: str | None = None,
) -> None:
    seen = {str(h).strip() for h in file_headers if h is not None and str(h).strip()}
    template_id, sheet_name = _MODULE_TEMPLATE[module]
    spec = _template_sheet(template_id, sheet_name)
    expected_set = {c.name for c in spec.columns}
    required_set = {c.name for c in spec.columns if c.required}
    where = _location(source_file, sheet)
    unknown = seen - expected_set - AV_EXPORT_AUDIT_HEADERS
    if unknown:
        names = ", ".join(sorted(unknown))
        expected_preview = ", ".join(sorted(expected_set)[:8])
        msg = (
            f"{where}: {module.value} export has unknown columns: {names}; "
            f"expected layout from template {template_id} sheet {sheet_name!r} "
            f"(e.g. {expected_preview}, …)"
        )
        raise ValueError(msg)
    missing = required_set - seen
    if missing:
        msg = (
            f"{where}: {module.value} export missing required columns: "
            f"{', '.join(sorted(missing))}; "
            f"expected from template {template_id} sheet {sheet_name!r}"
        )
        raise ValueError(msg)


def _cell_empty(value: object) -> bool:
    return value is None or str(value).strip() == ""


def _parse_decimal_cell(value: object) -> Decimal:
    if isinstance(value, bool) or isinstance(value, datetime):
        raise InvalidOperation
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, (int, float)):
        number = Decimal(str(value))
    else:
        number = Decimal(str(value).strip().replace(",", ""))
    if not number.is_finite():
        raise InvalidOperation
    return number


def _parse_date_cell(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return parse_row_date(value)


def validate_row_cells(
    module: AvModule,
    row: Mapping[str, Any],
    *,
    source_file: str,
    sheet: str,
    row_no: int,
) -> None:
    """Reject blank required cells and unparseable dates or decimals.

    Empty data rows are removed before this runs. A non-empty row with a bad
    required value raises; it is not skipped and a bad amount is not stored as zero.
    """
    template_id, template_sheet = _MODULE_TEMPLATE[module]
    spec = _template_sheet(template_id, template_sheet)
    prefix = (
        f"{source_file} sheet {sheet!r} row {row_no}: "
        f"expected template {template_id} sheet {template_sheet!r}"
    )
    for col in spec.columns:
        if col.name not in row:
            if col.required:
                msg = f"{prefix}; required column {col.name!r} is missing"
                raise ValueError(msg)
            continue
        raw = row[col.name]
        if _cell_empty(raw):
            if col.required:
                msg = f"{prefix}; required column {col.name!r} is empty"
                raise ValueError(msg)
            continue
        if col.type == ColumnType.DATE:
            if _parse_date_cell(raw) is None:
                msg = f"{prefix}; could not parse date in {col.name!r} (value {raw!r})"
                raise ValueError(msg)
        elif col.type == ColumnType.DECIMAL:
            try:
                _parse_decimal_cell(raw)
            except (InvalidOperation, ValueError) as exc:
                msg = f"{prefix}; column {col.name!r} value {raw!r} is not a decimal"
                raise ValueError(msg) from exc
        elif (
            col.type == ColumnType.ENUM
            and col.allowed_values
            and str(raw) not in col.allowed_values
        ):
            msg = f"{prefix}; column {col.name!r} value {raw!r} is not allowed"
            raise ValueError(msg)