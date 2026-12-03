"""Tax-lot app flow (Excel in → master xlsx + Tie-Out)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from statement_pipeline.app.run_tax_lot import run_tax_lot
from statement_pipeline.app.types import TaxLotRunRequest
from statement_pipeline.app.web import app

REPO = Path(__file__).resolve().parents[1]


def _write_minimal_taxlot_xlsx(path: Path, *, reported: Decimal) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Tax Lots"
    ws.append(
        [
            "Account",
            "As-Of Date",
            "Security ID",
            "ISIN",
            "Ticker",
            "Description",
            "Trade Date",
            "Quantity",
            "Cost (Base)",
            "Market Value (Base)",
        ]
    )
    ws.append(
        [
            "TEST-001",
            date(2026, 1, 31),
            "037833100",
            "US0378331005",
            "AAPL",
            "Apple Inc",
            date(2024, 6, 1),
            100,
            15000,
            20000,
        ]
    )
    ws.append(
        [
            "TEST-001",
            date(2026, 1, 31),
            "594918104",
            "US5949181045",
            "MSFT",
            "Microsoft",
            date(2024, 8, 1),
            50,
            10000,
            17500,
        ]
    )
    totals = wb.create_sheet("Source Totals")
    totals.append(["Reported Total Market Value (Base)", reported])
    wb.save(path)


def test_excel_tax_lot_tie_out_zero_residual(tmp_path: Path) -> None:
    xlsx = tmp_path / "lots.xlsx"
    _write_minimal_taxlot_xlsx(xlsx, reported=Decimal("37500"))
    result = run_tax_lot(TaxLotRunRequest(path=xlsx, repo_root=REPO, run_dir=tmp_path / "runs"))
    assert result.status == "ok", result.errors
    assert result.tie_out is not None
    assert result.tie_out.residual == Decimal("0")
    master = result.artifacts["tax_lot_master.xlsx"]
    wb = load_workbook(master, data_only=True)
    assert "Tie-Out" in wb.sheetnames
    assert "Tax Lots" in wb.sheetnames
    assert wb["Tax Lots"].max_row == 3


def test_excel_tax_lot_reports_residual(tmp_path: Path) -> None:
    xlsx = tmp_path / "lots.xlsx"
    _write_minimal_taxlot_xlsx(xlsx, reported=Decimal("37000"))
    result = run_tax_lot(TaxLotRunRequest(path=xlsx, repo_root=REPO, run_dir=tmp_path / "runs"))
    assert result.status == "ok"
    assert result.tie_out is not None
    assert result.tie_out.residual == Decimal("500")
    assert any("residual" in w.lower() for w in result.warnings)


def test_http_tax_lot_upload(tmp_path: Path) -> None:
    xlsx = tmp_path / "lots.xlsx"
    _write_minimal_taxlot_xlsx(xlsx, reported=Decimal("37500"))
    client = TestClient(app)
    with xlsx.open("rb") as fh:
        resp = client.post(
            "/tax-lot/run",
            files={
                "file": (
                    xlsx.name,
                    fh,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            follow_redirects=False,
        )
    assert resp.status_code == 303
    run_id = resp.headers["location"].rstrip("/").split("/")[-1]
    page = client.get(f"/tax-lot/results/{run_id}")
    assert page.status_code == 200
    assert "37500" in page.text