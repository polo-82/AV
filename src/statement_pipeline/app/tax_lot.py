"""Tax-lot master export and tie-out (no plugging)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook, load_workbook

from statement_pipeline.models import Statement
from statement_pipeline.tax_lot_tieout import build_tax_lot_tieout
from statement_pipeline.templates.registry import load_template
from statement_pipeline.templates.writer import export_statement

_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "templates"


@dataclass(frozen=True)
class TaxLotTieOut:
    lots_market_value_sum: Decimal
    source_reported_total_mv: Decimal | None
    residual: Decimal | None
    source_total_missing: bool = False


def compute_tax_lot_tieout(statement: Statement) -> TaxLotTieOut:
    report = build_tax_lot_tieout(statement)
    missing = any(line.expected == "MISSING" for line in report.lines)
    return TaxLotTieOut(
        report.lots_market_value_sum,
        report.source_reported_total_mv,
        report.worst_residual,
        missing,
    )


def _append_tie_out_sheet(path: Path, statement: Statement) -> None:
    report = build_tax_lot_tieout(statement)
    wb = load_workbook(path)
    if "Tie-Out" in wb.sheetnames:
        del wb["Tie-Out"]
    ws = wb.create_sheet("Tie-Out")
    ws.append(["Metric", "Actual", "Expected", "Residual"])
    missing_expected = False
    for line in report.lines:
        if line.expected == "MISSING":
            missing_expected = True
            residual_cell = "not plugged"
        else:
            residual_cell = str(line.residual)
        ws.append([line.metric, line.actual, line.expected, residual_cell])
    if report.worst_residual > Decimal("0.01") or missing_expected:
        ws.append(
            [
                "Note",
                "Residuals are shown for review only — never adjusted in export rows.",
                "",
                "",
            ]
        )
    wb.save(path)


def write_tax_lot_master(path: Path, statement: Statement) -> tuple[int, TaxLotTieOut]:
    template = load_template("tax_lot_master", "1.0.0", templates_dir=_TEMPLATES_DIR)
    export_statement(statement, template, path)
    tie = compute_tax_lot_tieout(statement)
    _append_tie_out_sheet(path, statement)
    rows = len(statement.pages.tax_lot_details) or len(statement.pages.holdings)
    return rows, tie