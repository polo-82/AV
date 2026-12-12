"""AV snapshot import, storage, and reconcile classification (fixtures only)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook

from statement_pipeline.av_snapshot.headers import validate_headers
from statement_pipeline.av_snapshot.import_xlsx import import_snapshot_from_dir, import_workbook
from statement_pipeline.av_snapshot.models import AvModule, AvSnapshot, AvTransaction
from statement_pipeline.av_snapshot.reconcile import (
    ReconcileClass,
    classify_missing_row,
    classify_pipeline_row,
)
from statement_pipeline.av_snapshot.row_map import row_to_av_transaction
from statement_pipeline.av_snapshot.storage import snapshot_status_lines


@pytest.fixture()
def minimal_bc_xlsx(tmp_path: Path) -> Path:
    path = tmp_path / "Test_BankCash_sample.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "bc"
    headers = [
        "Entity *",
        "Account Name *",
        "Account Number *",
        "Type *",
        "Transaction Date*",
        "Ledger Account Name*",
        "Amount *",
        "Notes",
    ]
    ws.append(headers)
    ws.append(
        [
            "Entity",
            "JPM Checking",
            "xxxx1001",
            "Deposit",
            "15-Jan-2026",
            "Suspense",
            100.0,
            "",
        ]
    )
    wb.save(path)
    return path


def test_validate_and_import_bc_fixture(minimal_bc_xlsx: Path) -> None:
    module, sheet, txns = import_workbook(minimal_bc_xlsx)
    assert module == AvModule.BC
    assert sheet == "bc"
    assert len(txns) == 1
    assert txns[0].amount == Decimal("100")


def test_dedupe_row_hash() -> None:
    row = {
        "Entity *": "E",
        "Account Number *": "xxxx0001",
        "Type *": "Deposit",
        "Transaction Date*": "13-Feb-2026",
        "Amount *": 86.84,
    }
    a = row_to_av_transaction(row, module=AvModule.BC, source_file="a.xlsx")
    b = row_to_av_transaction(row, module=AvModule.BC, source_file="b.xlsx")
    assert a is not None and b is not None
    assert a.row_hash == b.row_hash


def _fixture_snapshot() -> AvSnapshot:
    txns = [
        AvTransaction(
            module=AvModule.HE,
            account_number="xxxx0001",
            txn_type="Contribution",
            txn_date=date(2026, 2, 17),
            amount=Decimal("86.84"),
            quantity=Decimal("86.84"),
            security_name="Demo Insured Deposits",
            source_file="he.xlsx",
            row_hash="abc",
        ),
        AvTransaction(
            module=AvModule.DE,
            account_number="xxxx0002",
            txn_type="Buy",
            txn_date=date(2026, 4, 15),
            amount=Decimal("1000"),
            quantity=Decimal("10"),
            symbol="TEST",
            isin="US1234567890",
            source_file="de.xlsx",
            row_hash="def",
        ),
    ]
    return AvSnapshot(
        client_id="demo_client",
        entity="Test",
        captured_at=datetime(2026, 11, 21, tzinfo=UTC),
        snapshot_date="2026-11-21",
        last_posted_date={"0002:de": date(2026, 3, 30), "0001:he": date(2026, 5, 28)},
        transactions=txns,
        files=[],
    )


def test_classify_after_cutoff() -> None:
    snap = _fixture_snapshot()
    row = {
        "account": "xxxx0002",
        "export": "de",
        "transaction_date": "15-Apr-2026",
        "amount": "1000",
        "isin": "US1234567890",
        "symbol": "TEST",
        "transaction_type": "Buy",
    }
    assert classify_pipeline_row(row, snapshot=snap) == ReconcileClass.AFTER_CUTOFF


def test_classify_he_date_shift() -> None:
    snap = _fixture_snapshot()
    row = {
        "account": "xxxx0001",
        "export": "he",
        "transaction_date": "13-Feb-2026",
        "amount": "86.84",
        "quantity": "86.84",
        "security_or_fund_name": "Demo Insured Deposits",
        "transaction_type": "Contribution",
    }
    assert classify_pipeline_row(row, snapshot=snap) == ReconcileClass.IN_AV_DATE_SHIFT


def test_classify_golden_in_live_av() -> None:
    snap = _fixture_snapshot()
    row = {
        "account": "xxxx0001",
        "export": "he",
        "side": "missing",
        "transaction_date": "17-Feb-2026",
        "amount": "86.84",
        "quantity": "86.84",
        "security_or_fund_name": "Demo Insured Deposits",
        "transaction_type": "Contribution",
    }
    assert classify_missing_row(row, snapshot=snap) == ReconcileClass.GOLDEN_IN_LIVE_AV


def _bc_workbook(path: Path, rows: list[list[object]]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "bc"
    ws.append(
        [
            "Entity *",
            "Account Name *",
            "Account Number *",
            "Type *",
            "Transaction Date*",
            "Ledger Account Name*",
            "Amount *",
            "Notes",
        ]
    )
    for row in rows:
        ws.append(row)
    wb.save(path)


def _bc_values(**overrides: object) -> list[object]:
    values: list[object] = [
        "Entity",
        "JPM Checking",
        "xxxx1001",
        "Deposit",
        "15-Jan-2026",
        "Suspense",
        100.0,
        "",
    ]
    for key, value in overrides.items():
        values[int(key)] = value
    return values


def test_blank_required_amount_is_not_imported_as_zero(tmp_path: Path) -> None:
    path = tmp_path / "blank_amount.xlsx"
    _bc_workbook(path, [_bc_values(**{"6": None})])
    with pytest.raises(ValueError, match="Amount \\*") as exc:
        import_workbook(path)
    message = str(exc.value)
    assert "blank_amount.xlsx" in message
    assert "sheet 'bc'" in message
    assert "av_bank_cash_ledger" in message
    assert "empty" in message


def test_unparseable_amount_is_not_stored_as_zero(tmp_path: Path) -> None:
    path = tmp_path / "bad_amount.xlsx"
    _bc_workbook(path, [_bc_values(**{"6": "n/a"})])
    with pytest.raises(ValueError, match="not a decimal") as exc:
        import_workbook(path)
    assert "av_bank_cash_ledger" in str(exc.value)
    assert "row 2" in str(exc.value)


def test_unparseable_date_names_template(tmp_path: Path) -> None:
    path = tmp_path / "bad_date.xlsx"
    _bc_workbook(path, [_bc_values(**{"4": "not-a-date"})])
    with pytest.raises(ValueError, match="could not parse date") as exc:
        import_workbook(path)
    message = str(exc.value)
    assert "bad_date.xlsx" in message
    assert "sheet 'bc'" in message
    assert "av_bank_cash_ledger" in message


def test_missing_required_column_names_template(tmp_path: Path) -> None:
    path = tmp_path / "missing_amount.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "bc"
    ws.append(["Entity *", "Account Name *", "Account Number *", "Type *", "Transaction Date*"])
    ws.append(["Entity", "Checking", "xxxx1001", "Deposit", "15-Jan-2026"])
    wb.save(path)
    with pytest.raises(ValueError, match="missing required columns") as exc:
        import_workbook(path)
    message = str(exc.value)
    assert "Amount *" in message
    assert "av_bank_cash_ledger" in message
    assert "sheet 'bc'" in message


def test_duplicate_rows_in_one_file_are_not_dropped(tmp_path: Path) -> None:
    path = tmp_path / "dup.xlsx"
    row = _bc_values()
    _bc_workbook(path, [row, row])
    with pytest.raises(ValueError, match="duplicate data row") as exc:
        import_workbook(path)
    assert "not dropped silently" in str(exc.value)


def test_cross_file_duplicates_are_counted(tmp_path: Path) -> None:
    source = tmp_path / "src"
    source.mkdir()
    row = _bc_values()
    _bc_workbook(source / "a_BankCash.xlsx", [row])
    _bc_workbook(source / "b_BankCash.xlsx", [row])
    snapshot = import_snapshot_from_dir("demo_client", source, tmp_path / "dest")
    assert len(snapshot.transactions) == 1
    assert snapshot.duplicate_rows_skipped == 1
    assert "duplicate_rows_skipped=1" in "\n".join(snapshot_status_lines(snapshot))


def test_unknown_headers_fail() -> None:
    with pytest.raises(ValueError, match="unknown columns"):
        validate_headers(
            AvModule.BC,
            ["Entity *", "Totally Fake Column"],
            source_file="bad.xlsx",
        )