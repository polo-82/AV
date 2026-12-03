"""Template registry, mapping, writer, and export behaviour."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from openpyxl import load_workbook

from statement_pipeline.export import execute_export
from statement_pipeline.models import Statement, TxnType
from statement_pipeline.templates.mapping import MappingContext, MappingError, evaluate_rule
from statement_pipeline.templates.models import (
    FieldRule,
    LookupOnMiss,
    LookupRule,
    TemplateStatus,
)
from statement_pipeline.templates.registry import (
    TemplateError,
    TemplateNotPublishedError,
    load_template,
    load_template_yaml,
    publish_template,
)
from statement_pipeline.templates.writer import export_statement

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
GOLDEN = ROOT / "tests" / "golden"
TEMPLATES = ROOT / "templates"


def _statement(name: str) -> Statement:
    return Statement.model_validate(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def test_golden_csv_export(tmp_path: Path) -> None:
    st = _statement("bank_cash_pass.json")
    template = load_template("bank_cash_import", "1.0.0", templates_dir=TEMPLATES)
    out = tmp_path / "out.csv"
    export_statement(st, template, out)
    golden_lines = (GOLDEN / "bank_cash_pass.csv").read_text(encoding="utf-8").splitlines()
    assert out.read_text(encoding="utf-8").splitlines() == golden_lines


def test_xlsx_headers_and_first_row(tmp_path: Path) -> None:
    st = _statement("bank_cash_pass.json")
    template = load_template("bank_cash_import", "1.0.0", templates_dir=TEMPLATES)
    out = tmp_path / "out.xlsx"
    export_statement(st, template, out)
    wb = load_workbook(out)
    ws = wb["Transactions"]
    assert [c.value for c in ws[1]] == [
        "Date",
        "Description",
        "Transaction Type",
        "Amount",
        "Currency",
        "Account",
    ]
    assert [c.value for c in ws[2]] == [
        "2024-01-05",
        "SYNTHETIC payroll deposit",
        "Credit",
        2000,
        "USD",
        "DEMO-CHK-8842",
    ]


def test_invalid_spec_fails_load() -> None:
    path = TEMPLATES / "example_bank_cash/bad_spec/1.0.0.yaml"
    with pytest.raises(TemplateError, match="unknown table 'missing_table'"):
        load_template_yaml(path)


def test_draft_template_refused() -> None:
    with pytest.raises(TemplateNotPublishedError, match="only published"):
        load_template("bank_cash_import", "1.0.1-draft", templates_dir=TEMPLATES)


def test_draft_allowed_with_flag() -> None:
    defn = load_template(
        "bank_cash_import",
        "1.0.1-draft",
        templates_dir=TEMPLATES,
        allow_draft=True,
    )
    assert defn.status == TemplateStatus.DRAFT


def test_publish_stamps_approval(tmp_path: Path) -> None:
    root = tmp_path / "templates"
    pack = root / "example_bank_cash" / "bank_cash_import"
    pack.mkdir(parents=True)
    src = TEMPLATES / "example_bank_cash/bank_cash_import/1.0.1-draft.yaml"
    shutil.copy(src, pack / "1.0.1-draft.yaml")
    published = publish_template(
        "bank_cash_import",
        "1.0.1-draft",
        "LKH",
        templates_dir=root,
    )
    assert published.status == TemplateStatus.PUBLISHED
    assert published.approved_by == "LKH"
    assert published.approved_at is not None
    on_disk = yaml.safe_load((pack / "1.0.1-draft.yaml").read_text(encoding="utf-8"))
    assert on_disk["status"] == "published"
    assert on_disk["approved_by"] == "LKH"


def test_lookup_miss_raises() -> None:
    template = load_template("bank_cash_import", "1.0.0", templates_dir=TEMPLATES)
    st = _statement("bank_cash_pass.json")
    txn = st.pages.txns[0].model_copy(update={"type": TxnType.BUY})
    rule = LookupRule(
        table="txn_type_labels",
        key=FieldRule(path="txn.type"),
        on_miss=LookupOnMiss.ERROR,
    )
    ctx = MappingContext(st, txn, template)
    with pytest.raises(MappingError, match="lookup miss"):
        evaluate_rule(rule, ctx)


def test_lookup_default_on_miss() -> None:
    template = load_template("bank_cash_import", "1.0.0", templates_dir=TEMPLATES)
    st = _statement("bank_cash_pass.json")
    txn = st.pages.txns[0].model_copy(update={"type": TxnType.BUY})
    rule = LookupRule(
        table="txn_type_labels",
        key=FieldRule(path="txn.type"),
        on_miss=LookupOnMiss.DEFAULT,
        default="Unmapped",
    )
    ctx = MappingContext(st, txn, template)
    assert evaluate_rule(rule, ctx) == "Unmapped"


def test_export_needs_review_still_writes(tmp_path: Path) -> None:
    st = _statement("bank_cash_fail_rollforward.json")
    out = tmp_path / "out.csv"
    runs = tmp_path / "runs"
    run = execute_export(
        st,
        template_id="bank_cash_import",
        template_version="1.0.0",
        out_path=out,
        templates_dir=TEMPLATES,
        runs_dir=runs,
    )
    assert out.is_file()
    assert run.status.value == "needs_review"
    assert any("needs_review" in n for n in run.notes)


def test_cli_export_pass(tmp_path: Path) -> None:
    out = tmp_path / "export.csv"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "statement_pipeline.cli",
            "export",
            str(FIXTURES / "bank_cash_pass.json"),
            "--template",
            "bank_cash_import",
            "--version",
            "1.0.0",
            "--out",
            str(out),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--templates-dir",
            str(TEMPLATES),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "Status: ok" in proc.stdout
    assert out.is_file()