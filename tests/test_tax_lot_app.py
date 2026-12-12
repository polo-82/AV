"""Tax-lot app flow (Excel in → master xlsx + Tie-Out)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from statement_pipeline.app.run_tax_lot import run_tax_lot
from statement_pipeline.app.tax_lot import compute_tax_lot_tieout
from statement_pipeline.app.types import TaxLotRunRequest
from statement_pipeline.app.web import app
from statement_pipeline.models import ReportedTotals, Statement, StatementPages, StatementType
from statement_pipeline.tax_lot_detail import TaxLotDetail

REPO = Path(__file__).resolve().parents[1]


def _write_minimal_taxlot_xlsx(path: Path, *, reported: Decimal | None) -> None:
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
    if reported is not None:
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


def test_missing_source_total_is_not_plugged_to_zero(tmp_path: Path) -> None:
    xlsx = tmp_path / "lots.xlsx"
    _write_minimal_taxlot_xlsx(xlsx, reported=None)
    result = run_tax_lot(TaxLotRunRequest(path=xlsx, repo_root=REPO, run_dir=tmp_path / "runs"))
    assert result.status == "ok", result.errors
    assert result.tie_out is not None
    assert result.tie_out.source_total_missing
    assert any("not plugged" in warning.lower() for warning in result.warnings)
    master = load_workbook(result.artifacts["tax_lot_master.xlsx"], data_only=True)
    values = [
        master["Tax Lots"].cell(row, _col(master["Tax Lots"], "Market Value (Base)")).value
        for row in range(2, 4)
    ]
    assert values == [20000, 17500]
    tie = master["Tie-Out"]
    expected = [tie.cell(row, 3).value for row in range(2, tie.max_row + 1)]
    residuals = [tie.cell(row, 4).value for row in range(2, tie.max_row + 1)]
    assert "MISSING" in expected
    assert "not plugged" in residuals


def test_holdings_price_gap_is_reported_and_market_value_stays(tmp_path: Path) -> None:
    xlsx = tmp_path / "holdings.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["Account Name", "Demo Household"])
    ws.append(["Report Timeframe", "Jan 31, 2026"])
    ws.append(
        [
            "Description",
            "Account Number",
            "Symbol",
            "Quantity",
            "Market Value (Issue)",
            "Original Cost (Issue)",
            "Latest Price (Issue)",
            "Unrealized Gain/Loss (Issue)",
            "Unit Cost (Issue)",
            "Original Quantity",
        ]
    )
    ws.append(["Demo Equity", "TEST-001", "DMEQ", 10, 100, 90, 5, 20, 8, 10])
    wb.save(xlsx)
    result = run_tax_lot(TaxLotRunRequest(path=xlsx, repo_root=REPO, run_dir=tmp_path / "runs"))
    assert result.status == "ok", result.errors
    assert result.tie_out is not None
    assert result.tie_out.residual == Decimal("50")
    master = load_workbook(result.artifacts["tax_lot_master.xlsx"], data_only=True)
    sheet = master["Tax Lots"]
    assert sheet.cell(2, _col(sheet, "Market Value (Base)")).value == 100
    assert sheet.cell(2, _col(sheet, "Cost (Base)")).value == 80
    note = " ".join(
        str(master["Tie-Out"].cell(row, 2).value or "")
        for row in range(2, master["Tie-Out"].max_row + 1)
    )
    assert "never adjusted" in note


def test_pershing_missing_banner_is_not_a_zero_pass() -> None:
    lot = TaxLotDetail(
        source_file="synthetic.xlsx",
        source_row=2,
        account="TEST-001",
        sub_acct="",
        account_name="Demo",
        as_of_date=date(2026, 1, 31),
        security_id="DMEQ",
        market_value_base=Decimal("40"),
        unreal_gl_total_base=Decimal("15"),
    )
    statement = Statement(
        id="lots",
        source_file="synthetic/lots.xlsx",
        source_sha256="cd" * 32,
        institution="Pershing",
        account_ref="TEST-001",
        statement_type=StatementType.TAX_LOT,
        period_start=date(2026, 1, 31),
        period_end=date(2026, 1, 31),
        currency="USD",
        reported_totals=ReportedTotals(excel_format="pershing_netx_ugl"),
        pages=StatementPages(tax_lot_details=[lot]),
    )
    tie = compute_tax_lot_tieout(statement)
    assert tie.source_total_missing
    assert tie.lots_market_value_sum == Decimal("40")
    assert lot.unreal_gl_total_base == Decimal("15")


def _col(sheet, header: str) -> int:
    for cell in sheet[1]:
        if cell.value == header:
            return cell.column
    msg = f"missing column {header}"
    raise AssertionError(msg)