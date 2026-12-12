"""Merge mapped rows and write AV template workbooks."""

from __future__ import annotations

from datetime import date as Date
from decimal import Decimal
from pathlib import Path
from typing import Any

from statement_pipeline.models import Statement
from statement_pipeline.pipeline.config import PipelineConfig
from statement_pipeline.templates.mapping import audit_mapped_sheet, map_sheet_rows
from statement_pipeline.templates.registry import load_template
from statement_pipeline.templates.writer import write_xlsx


def _cell_key(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, Date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value).strip()


def sort_rows(rows: list[dict[str, Any]], headers: list[str]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: tuple(_cell_key(r.get(h)) for h in headers))


def export_merged_workbook(
    slug: str,
    statements: list[Statement],
    pipeline: PipelineConfig,
    out_path: Path,
) -> tuple[int, list[str]]:
    template_id = pipeline.template_for(slug)
    template = load_template(template_id, "1.0.0", allow_draft=True)
    sheet = template.sheets[0]
    headers = [c.name for c in sheet.columns]
    merged: list[dict[str, Any]] = []
    issues: list[str] = []
    for st in statements:
        try:
            mapped = map_sheet_rows(st, template, sheet)
            issues.extend(audit_mapped_sheet(st, template, sheet, mapped))
            merged.extend(mapped)
        except Exception as exc:
            issues.append(f"{st.source_file} [{slug}]: {exc}")
    merged = sort_rows(merged, headers)
    write_xlsx(out_path, template, {sheet.name: merged})
    return len(merged), issues