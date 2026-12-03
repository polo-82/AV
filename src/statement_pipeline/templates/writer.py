"""Write mapped template output to CSV or XLSX."""

from __future__ import annotations

import csv
from datetime import date as Date
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet

from statement_pipeline.models import Statement
from statement_pipeline.templates.mapping import map_statement
from statement_pipeline.templates.models import TemplateDef


def _csv_cell_value(value: str | Decimal | Date | None) -> str:
    if value is None:
        return ""
    if isinstance(value, Date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _xlsx_cell_value(
    value: str | Decimal | Date | None,
) -> str | Decimal | Date | int | float | None:
    if value is None:
        return None
    if isinstance(value, Date):
        return value
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        as_float = float(value)
        if Decimal(str(as_float)) == value:
            return as_float
        return format(value, "f")
    return value


def write_csv(
    path: Path,
    template: TemplateDef,
    sheet_rows: dict[str, list[dict[str, str | Decimal | Date | None]]],
) -> None:
    if len(template.sheets) != 1:
        msg = "CSV export supports exactly one sheet template"
        raise ValueError(msg)
    sheet = template.sheets[0]
    rows = sheet_rows[sheet.name]
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = [col.name for col in sheet.columns]
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({h: _csv_cell_value(row.get(h)) for h in headers})


def write_xlsx(
    path: Path,
    template: TemplateDef,
    sheet_rows: dict[str, list[dict[str, str | Decimal | Date | None]]],
) -> None:
    wb = Workbook()
    default = wb.active
    if default is not None:
        wb.remove(default)
    for sheet_def in template.sheets:
        ws: Worksheet = wb.create_sheet(title=sheet_def.name[:31])
        headers = [col.name for col in sheet_def.columns]
        ws.append(headers)
        for row in sheet_rows.get(sheet_def.name, []):
            ws.append([_xlsx_cell_value(row[h]) for h in headers])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def export_statement(
    statement: Statement,
    template: TemplateDef,
    out_path: Path,
) -> dict[str, list[dict[str, str | Decimal | Date | None]]]:
    sheet_rows = map_statement(template, statement)
    suffix = out_path.suffix.lower()
    if suffix == ".csv":
        write_csv(out_path, template, sheet_rows)
    elif suffix in {".xlsx", ".xlsm"}:
        write_xlsx(out_path, template, sheet_rows)
    else:
        raise ValueError(f"unsupported export format '{suffix}' (use .csv or .xlsx)")
    return sheet_rows