"""Behavioural tests for validation and runs."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from statement_pipeline.models import Statement
from statement_pipeline.runs import execute_validation_run
from statement_pipeline.validation import run_validation

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def _load(name: str) -> Statement:
    return Statement.model_validate(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def test_bank_pass_all_checks():
    st = _load("bank_cash_pass.json")
    results = run_validation(st)
    assert all(r.passed for r in results)
    ids = {r.check_id for r in results}
    assert "cash_rollforward" in ids
    assert "txn_type_bucket_totals" in ids


def test_bank_fail_rollforward_and_duplicates():
    st = _load("bank_cash_fail_rollforward.json")
    results = run_validation(st)
    by_id = {r.check_id: r for r in results}
    assert not by_id["cash_rollforward"].passed
    assert not by_id["duplicate_rows"].passed
    assert not by_id["row_counts"].passed


def test_brokerage_holdings_total():
    st = _load("brokerage_holdings_pass.json")
    results = run_validation(st)
    by_id = {r.check_id: r for r in results}
    assert by_id["holdings_market_value_total"].passed
    assert by_id["row_counts"].passed


def test_run_record_status_needs_review(tmp_path: Path):
    st = _load("bank_cash_fail_rollforward.json")
    run = execute_validation_run(st, runs_dir=tmp_path, idempotent=False)
    assert run.status.value == "needs_review"
    assert any(not c.passed for c in run.validation_results)
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1
    on_disk = json.loads(files[0].read_text(encoding="utf-8"))
    assert on_disk["status"] == "needs_review"


def test_run_idempotent(tmp_path: Path):
    st = _load("bank_cash_pass.json")
    first = execute_validation_run(st, runs_dir=tmp_path, idempotent=True)
    second = execute_validation_run(st, runs_dir=tmp_path, idempotent=True)
    assert first.run_id == second.run_id
    assert len(list(tmp_path.glob("*.json"))) == 1


@pytest.mark.parametrize(
    ("fixture", "exit_code", "snippet"),
    [
        ("bank_cash_pass.json", 0, "Status: ok"),
        ("bank_cash_fail_rollforward.json", 1, "Status: needs_review"),
    ],
)
def test_cli_validate(fixture: str, exit_code: int, snippet: str, tmp_path: Path):
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "statement_pipeline.cli",
            "validate",
            str(FIXTURES / fixture),
            "--runs-dir",
            str(tmp_path),
            "--no-idempotent",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == exit_code
    assert snippet in proc.stdout
    if exit_code == 1:
        assert "[FAIL]" in proc.stdout