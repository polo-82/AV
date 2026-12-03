"""AV sample template import behaviour."""

from __future__ import annotations

import json
from datetime import date as Date
from pathlib import Path

import pytest
import yaml
from openpyxl import load_workbook

from statement_pipeline.export import execute_export
from statement_pipeline.models import (
    ReportedTotals,
    RunStatus,
    Statement,
    StatementPages,
    StatementType,
)
from statement_pipeline.templates.import_sample import import_sample, read_sample_workbook
from statement_pipeline.templates.registry import (
    TemplateNotPublishedError,
    load_template,
    load_template_yaml,
)

SAMPLES = Path("templates/av/_samples")
TEMPLATES = Path("templates")
_SAMPLE_XLS = SAMPLES / "bank_cash_ledger_04226d02.xls"
pytestmark = pytest.mark.skipif(
    not _SAMPLE_XLS.is_file(),
    reason="AV template import samples are not shipped in the public repository",
)


def test_import_is_deterministic(tmp_path: Path) -> None:
    sample = _SAMPLE_XLS
    out_a = import_sample(
        sample,
        pack="av",
        template_id="test_deterministic",
        version="1.0.0",
        templates_dir=tmp_path,
    )
    out_b = import_sample(
        sample,
        pack="av",
        template_id="test_deterministic",
        version="1.0.0",
        templates_dir=tmp_path,
    )
    def normalize(text: str) -> str:
        data = yaml.safe_load(text)
        data.pop("imported_at", None)
        return yaml.safe_dump(data, sort_keys=True)

    assert normalize(out_a.read_text(encoding="utf-8")) == normalize(
        out_b.read_text(encoding="utf-8")
    )


def test_headers_match_sample_after_import() -> None:
    sample = SAMPLES / "direct_equity_txn_97cae36e.xls"
    yaml_path = TEMPLATES / "av" / "av_direct_equity_txn" / "1.0.0.yaml"
    sample_sheets = read_sample_workbook(sample)
    defn = load_template_yaml(yaml_path)
    assert [c.name for c in defn.sheets[0].columns] == sample_sheets[0].headers


def test_header_round_trip_through_export(tmp_path: Path) -> None:
    sample = SAMPLES / "bank_cash_ledger_04226d02.xls"
    expected_headers = read_sample_workbook(sample)[0].headers
    defn = load_template("av_bank_cash_ledger", "1.0.0", templates_dir=TEMPLATES, allow_draft=True)
    statement = Statement(
        id="header-roundtrip",
        source_file="synthetic/empty.json",
        source_sha256="0" * 64,
        institution="Demo",
        account_ref="DEMO",
        statement_type=StatementType.BANK,
        period_start=Date(2024, 1, 1),
        period_end=Date(2024, 1, 31),
        currency="USD",
        reported_totals=ReportedTotals(),
        pages=StatementPages(),
    )
    out = tmp_path / "headers.xlsx"
    execute_export(
        statement,
        template_id="av_bank_cash_ledger",
        template_version="1.0.0",
        out_path=out,
        templates_dir=TEMPLATES,
        runs_dir=tmp_path / "runs",
        allow_draft=True,
    )
    wb = load_workbook(out)
    sheet_name = defn.sheets[0].name
    headers = [c.value for c in wb[sheet_name][1]]
    assert headers == expected_headers


def test_draft_av_template_refused_without_allow_draft() -> None:
    with pytest.raises(TemplateNotPublishedError):
        load_template("av_mutualfund_txn", "1.0.0", templates_dir=TEMPLATES)


def test_draft_export_refused_without_allow_draft(tmp_path: Path) -> None:
    statement = Statement.model_validate(
        json.loads((Path("fixtures/bank_cash_pass.json")).read_text(encoding="utf-8"))
    )
    with pytest.raises(TemplateNotPublishedError):
        execute_export(
            statement,
            template_id="av_bank_cash_ledger",
            template_version="1.0.0",
            out_path=tmp_path / "out.xlsx",
            templates_dir=TEMPLATES,
            runs_dir=tmp_path / "runs",
            allow_draft=False,
        )


def test_todo_mapping_blocks_export_with_rows(tmp_path: Path) -> None:
    statement = Statement.model_validate(
        json.loads((Path("fixtures/bank_cash_pass.json")).read_text(encoding="utf-8"))
    )
    run = execute_export(
        statement,
        template_id="av_mutualfund_txn",
        template_version="1.0.0",
        out_path=tmp_path / "out.xlsx",
        templates_dir=TEMPLATES,
        runs_dir=tmp_path / "runs",
        allow_draft=True,
    )
    assert run.status == RunStatus.FAILED
    assert any("export failed" in note for note in run.notes)

