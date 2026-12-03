"""Import AV (or other) spreadsheet samples into draft TemplateDef YAML."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import xlrd
import yaml
from openpyxl import load_workbook

from statement_pipeline.models import StatementType
from statement_pipeline.templates.import_presets import apply_column_presets
from statement_pipeline.templates.models import (
    AppliesTo,
    ColumnDef,
    ColumnType,
    RowSource,
    SheetDef,
    TemplateDef,
    TemplateStatus,
    TodoRule,
)
from statement_pipeline.templates.registry import DEFAULT_TEMPLATES_DIR, validate_template_semantics

DATE_HINTS = ("date", "as of", "cleared", "settle", "trade", "transfer")
DECIMAL_HINTS = (
    "amount",
    "price",
    "quantity",
    "units",
    "rate",
    "fee",
    "charge",
    "tax",
    "interest",
    "gain",
    "loss",
    "expense",
    "dividend",
    "brokerage",
    "duty",
)


@dataclass(frozen=True)
class SampleSheet:
    name: str
    header_row_index: int
    headers: list[str]
    required: list[bool]
    data_row_count: int


@dataclass(frozen=True)
class SampleProfile:
    template_id: str
    display_name: str
    statement_type: StatementType
    row_source: RowSource
    module: str


def _normalize_header(text: object) -> str:
    return str(text or "").strip()


def _infer_required(header: str) -> bool:
    return "*" in header


def _clean_header_name(header: str) -> str:
    return header.replace("*", "").strip()


def _infer_column_type(header: str) -> ColumnType:
    lower = _clean_header_name(header).lower()
    if any(h in lower for h in DATE_HINTS):
        return ColumnType.DATE
    if any(h in lower for h in DECIMAL_HINTS):
        return ColumnType.DECIMAL
    return ColumnType.STRING


def _count_data_rows_xls(sheet: xlrd.sheet.Sheet, header_row: int) -> int:
    count = 0
    for r in range(header_row + 1, sheet.nrows):
        if any(_normalize_header(sheet.cell_value(r, c)) for c in range(sheet.ncols)):
            count += 1
    return count


def _read_xls(path: Path) -> list[SampleSheet]:
    book = xlrd.open_workbook(str(path))
    sheets: list[SampleSheet] = []
    for idx in range(book.nsheets):
        sh = book.sheet_by_index(idx)
        if sh.nrows == 0:
            continue
        header_row = 0
        headers = [_normalize_header(sh.cell_value(header_row, c)) for c in range(sh.ncols)]
        while headers and headers[-1] == "":
            headers.pop()
        if not any(headers):
            continue
        required = [_infer_required(h) for h in headers]
        sheets.append(
            SampleSheet(
                name=sh.name,
                header_row_index=header_row,
                headers=headers,
                required=required,
                data_row_count=_count_data_rows_xls(sh, header_row),
            )
        )
    return sheets


def _read_xlsx(path: Path) -> list[SampleSheet]:
    book = load_workbook(path, data_only=True, read_only=True)
    sheets: list[SampleSheet] = []
    for name in book.sheetnames:
        ws = book[name]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        header_row = 0
        headers = [_normalize_header(v) for v in rows[header_row]]
        while headers and headers[-1] == "":
            headers.pop()
        if not any(headers):
            continue
        data = 0
        for row in rows[header_row + 1 :]:
            if row and any(_normalize_header(v) for v in row):
                data += 1
        sheets.append(
            SampleSheet(
                name=name,
                header_row_index=header_row,
                headers=headers,
                required=[_infer_required(h) for h in headers],
                data_row_count=data,
            )
        )
    return sheets


def read_sample_workbook(path: Path) -> list[SampleSheet]:
    suffix = path.suffix.lower()
    if suffix == ".xls":
        return _read_xls(path)
    if suffix in {".xlsx", ".xlsm"}:
        return _read_xlsx(path)
    msg = f"unsupported sample format '{suffix}'"
    raise ValueError(msg)


def infer_profile(sheets: list[SampleSheet], template_id: str) -> SampleProfile:
    main = sheets[0]
    headers = " ".join(h.lower() for h in main.headers)
    if "ledger account" in headers and "check #" in headers.lower():
        return SampleProfile(
            template_id,
            "AV bank/cash ledger transactions",
            StatementType.BANK,
            RowSource.TXNS,
            "bank_cash_ledger",
        )
    if "direct_equity" in main.name.lower() or (
        "exchange" in headers and "scrip name" in headers
    ):
        return SampleProfile(
            template_id,
            "AV direct equity / brokerage transactions",
            StatementType.BROKERAGE,
            RowSource.TXNS,
            "direct_equity",
        )
    if "mutualfund" in main.name.lower() or "folio_number" in headers.replace(" ", "_"):
        return SampleProfile(
            template_id,
            "AV mutual fund transactions",
            StatementType.BROKERAGE,
            RowSource.TXNS,
            "mutualfund",
        )
    if "fixed_income" in main.name.lower() or "clean price" in headers:
        return SampleProfile(
            template_id,
            "AV fixed income transactions",
            StatementType.BROKERAGE,
            RowSource.TXNS,
            "fixed_income",
        )
    if "quantity" in headers and "fund name" in headers:
        return SampleProfile(
            template_id,
            "AV PE fund transactions (units)",
            StatementType.PE,
            RowSource.FUND_FLOWS,
            "unitized_fund",
        )
    if "fund name" in headers and "total amount" in headers:
        return SampleProfile(
            template_id,
            "AV PE fund transaction upload",
            StatementType.PE,
            RowSource.FUND_FLOWS,
            "managed_fund",
        )
    if "fund name" in headers:
        return SampleProfile(
            template_id,
            "AV PE fund transactions (amount)",
            StatementType.PE,
            RowSource.FUND_FLOWS,
            "pe_fund_amount",
        )
    return SampleProfile(
        template_id,
        "AV import template",
        StatementType.BANK,
        RowSource.TXNS,
        "unknown",
    )


def _todo_mapping(header: str) -> TodoRule:
    return TodoRule(reason=f"Map AV column '{_clean_header_name(header)}' to canonical fields")


def build_template_def(
    *,
    template_id: str,
    pack: str,
    version: str,
    sheets: list[SampleSheet],
    profile: SampleProfile,
    source_path: Path,
) -> TemplateDef:
    sheet_defs: list[SheetDef] = []
    for sh in sheets:
        columns: list[ColumnDef] = []
        for header, req in zip(sh.headers, sh.required, strict=True):
            columns.append(
                ColumnDef(
                    name=header,
                    type=_infer_column_type(header),
                    required=req,
                    mapping=_todo_mapping(header),
                )
            )
        sheet_defs.append(
            SheetDef(name=sh.name, columns=columns, row_source=profile.row_source)
        )
    defn = TemplateDef(
        id=template_id,
        name=profile.display_name,
        pack=pack,
        version=version,
        status=TemplateStatus.DRAFT,
        applies_to=AppliesTo(
            statement_type=profile.statement_type,
            module=profile.module,
        ),
        sheets=sheet_defs,
    )
    defn = apply_column_presets(defn, source_path=source_path)
    return defn


def import_sample(
    sample_path: Path,
    *,
    pack: str,
    template_id: str,
    version: str = "1.0.0",
    templates_dir: Path | None = None,
) -> Path:
    sheets = read_sample_workbook(sample_path)
    if not sheets:
        msg = f"no importable sheets in {sample_path}"
        raise ValueError(msg)
    profile = infer_profile(sheets, template_id)
    defn = build_template_def(
        template_id=template_id,
        pack=pack,
        version=version,
        sheets=sheets,
        profile=profile,
        source_path=sample_path,
    )
    validate_template_semantics(defn, sample_path, allow_todo=True)
    root = templates_dir or DEFAULT_TEMPLATES_DIR
    out_dir = root / pack / template_id
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{version}.yaml"
    payload = defn.model_dump(mode="json", exclude_none=True)
    payload["imported_from"] = sample_path.name
    payload["imported_at"] = datetime.now().astimezone().isoformat()
    payload["imported_sha256"] = hashlib.sha256(sample_path.read_bytes()).hexdigest()
    out_path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return out_path


def headers_from_template(defn: TemplateDef) -> list[list[str]]:
    return [[col.name for col in sheet.columns] for sheet in defn.sheets]