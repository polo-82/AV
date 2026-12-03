"""Validate AV export headers against published import templates."""

from __future__ import annotations

from statement_pipeline.av_snapshot.models import AvModule
from statement_pipeline.templates.models import SheetDef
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


def expected_headers(module: AvModule) -> tuple[str, ...]:
    template_id, sheet_name = _MODULE_TEMPLATE[module]
    sheet = _template_sheet(template_id, sheet_name)
    return tuple(c.name for c in sheet.columns)


def validate_headers(module: AvModule, file_headers: list[str], *, source_file: str) -> None:
    seen = {str(h).strip() for h in file_headers if h is not None and str(h).strip()}
    template_id, sheet_name = _MODULE_TEMPLATE[module]
    sheet = _template_sheet(template_id, sheet_name)
    expected_set = {c.name for c in sheet.columns}
    required_set = {c.name for c in sheet.columns if c.required}
    unknown = seen - expected_set - AV_EXPORT_AUDIT_HEADERS
    if unknown:
        names = ", ".join(sorted(unknown))
        expected_preview = ", ".join(sorted(expected_set)[:8])
        msg = (
            f"{source_file}: {module.value} export has unknown columns: {names}; "
            f"expected layout from template {template_id} sheet {sheet_name!r} "
            f"(e.g. {expected_preview}, …)"
        )
        raise ValueError(msg)
    missing = required_set - seen
    if missing:
        msg = (
            f"{source_file}: {module.value} export missing required columns: "
            f"{', '.join(sorted(missing))}; "
            f"expected from template {template_id} sheet {sheet_name!r}"
        )
        raise ValueError(msg)