"""Loud audit checks: residuals, mapping, and review completeness.

Fixtures are synthetic. These tests do not change routing; they record gaps
the export would otherwise hide.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from statement_pipeline.clients.models import (
    ClientAccount,
    ClientConfig,
    ClientDefaults,
    ClientEntity,
    ReviewConfig,
)
from statement_pipeline.models import (
    AVExportContext,
    ReportedTotals,
    SourceRef,
    Statement,
    StatementPages,
    StatementType,
    Txn,
    TxnType,
)
from statement_pipeline.pipeline.config import PipelineConfig
from statement_pipeline.pipeline.export_batch import export_merged_workbook
from statement_pipeline.pipeline.review import build_review, review_omissions, write_review
from statement_pipeline.pipeline.tie_out import classify_pershing_cash_tie_out
from statement_pipeline.templates.mapping import audit_mapped_sheet, map_sheet_rows
from statement_pipeline.templates.models import (
    AppliesTo,
    ColumnDef,
    ColumnType,
    ConstRule,
    RowSource,
    SheetDef,
    SplitRule,
    TemplateDef,
    TemplateStatus,
)
from statement_pipeline.templates.registry import load_template

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def _client() -> ClientConfig:
    return ClientConfig(
        client_id="demo_audit",
        entity=ClientEntity(name="Demo Entity A", entity_id="1", pan_number="1"),
        defaults=ClientDefaults(),
        review=ReviewConfig(),
        accounts={
            "pershing_a": ClientAccount(
                institution="Pershing",
                account_suffix="0001",
                statement_type="brokerage",
                account_display_name="Demo Pershing x0001",
                account_number_masked="xxxx0001",
            )
        },
    )


def _txn(**overrides: object) -> Txn:
    payload: dict[str, object] = {
        "date": date(2026, 1, 15),
        "type": TxnType.DEPOSIT,
        "description": "SYNTHETIC deposit",
        "amount": Decimal("10.00"),
        "currency": "USD",
        "route": "av_bank_cash_ledger",
        "source_ref": SourceRef(page=1, snippet="synthetic"),
    }
    payload.update(overrides)
    return Txn.model_validate(payload)


def _statement(**overrides: object) -> Statement:
    payload: dict[str, object] = {
        "id": "stmt-synthetic",
        "source_file": "synthetic/audit.json",
        "source_sha256": "ab" * 32,
        "institution": "Pershing",
        "account_ref": "xxxx0001",
        "statement_type": StatementType.BROKERAGE,
        "period_start": date(2026, 1, 1),
        "period_end": date(2026, 1, 31),
        "currency": "USD",
        "export_context": AVExportContext(
            entity_name="Demo Entity A",
            account_display_name="Demo Pershing x0001",
            account_number_masked="xxxx0001",
        ),
        "reported_totals": ReportedTotals(),
        "pages": StatementPages(),
    }
    payload.update(overrides)
    return Statement.model_validate(payload)


def _review(st: Statement, **kwargs: object):
    payload = {
        "client": _client(),
        "statements": [st],
        "row_counts": {},
        "export_issues": [],
        "discovery_errors": [],
        "pipeline_errors": [],
        "golden_dir": None,
    }
    payload.update(kwargs)
    return build_review(**payload)  # type: ignore[arg-type]


def test_dividend_outside_narrow_rollforward_fails_canonical_check() -> None:
    statement = _statement(
        institution="Demo Community Bank",
        statement_type=StatementType.BANK,
        reported_totals=ReportedTotals(
            opening_balance=Decimal("100.00"),
            closing_balance=Decimal("100.00"),
        ),
        pages=StatementPages(
            txns=[
                _txn(
                    type=TxnType.DIVIDEND,
                    amount=Decimal("25.00"),
                    description="SYNTHETIC dividend",
                )
            ]
        ),
    )
    bundle = _review(statement)
    narrow = [row for row in bundle.rows if row.category == "tie_out"]
    assert narrow and all(row.status == "ok" for row in narrow)
    canonical = [row for row in bundle.rows if row.category == "tie_out_cash_rollforward"]
    assert len(canonical) == 1
    assert canonical[0].status == "fail"
    assert Decimal(canonical[0].difference) == Decimal("25.00")


def test_bank_pass_fixture_has_no_extra_rollforward_failure() -> None:
    statement = Statement.model_validate(
        json.loads((FIXTURES / "bank_cash_pass.json").read_text(encoding="utf-8"))
    )
    bundle = _review(statement)
    assert not any(
        row.category == "tie_out_cash_rollforward" and row.status == "fail" for row in bundle.rows
    )


def test_zero_opening_is_not_plugged_to_a_zero_residual() -> None:
    statement = _statement(
        reported_totals=ReportedTotals(
            txn_type_totals={
                "cash_summary_opening": Decimal("0"),
                "cash_summary_closing": Decimal("40"),
                "sweep_subtotal_opening": Decimal("0"),
                "sweep_subtotal_closing": Decimal("0"),
            }
        )
    )
    aggregate = classify_pershing_cash_tie_out(statement, _client())
    assert aggregate is not None
    assert aggregate.difference == Decimal("40.00")
    bundle = _review(statement)
    bc_fail = [
        row
        for row in bundle.rows
        if row.category == "tie_out_cash" and row.component == "bc" and row.status == "fail"
    ]
    assert bc_fail
    assert Decimal(bc_fail[0].metric) == Decimal("40.00")
    aggregate_rows = [row for row in bundle.rows if row.category == "tie_out_cash_aggregate"]
    assert aggregate_rows and aggregate_rows[0].status == "warn"
    assert Decimal(aggregate_rows[0].difference) == Decimal("40.00")


def test_unexplained_component_residual_stays_and_review_still_writes(tmp_path: Path) -> None:
    statement = _statement(
        reported_totals=ReportedTotals(
            txn_type_totals={
                "cash_summary_opening": Decimal("1000"),
                "cash_summary_closing": Decimal("1000"),
                "mmf_market_value_opening": Decimal("100"),
                "mmf_market_value_closing": Decimal("250"),
            }
        )
    )
    bundle = _review(statement, row_counts={"he": 0})
    he = next(
        row for row in bundle.rows if row.category == "tie_out_cash" and row.component == "he"
    )
    assert he.status == "fail"
    assert Decimal(he.metric) == Decimal("150")
    assert "explained_by_missing_rows" not in he.detail
    assert any("tie_out_cash_golden" in err for err in bundle.errors)
    write_review(tmp_path, bundle, client_id="demo_audit", elapsed_s=0.2)
    markdown = (tmp_path / "review.md").read_text(encoding="utf-8")
    csv_text = (tmp_path / "review.csv").read_text(encoding="utf-8")
    assert review_omissions(bundle, markdown, csv_text) == []
    assert he.detail in markdown
    assert "150.00" in markdown


def test_explained_income_keeps_the_raw_difference(tmp_path: Path) -> None:
    statement = _statement(
        reported_totals=ReportedTotals(
            txn_type_totals={
                "cash_summary_opening": Decimal("1000"),
                "cash_summary_closing": Decimal("1000"),
                "mmf_market_value_opening": Decimal("100"),
                "mmf_market_value_closing": Decimal("100"),
                "mmf_statement_income": Decimal("50"),
            }
        ),
        pages=StatementPages(
            txns=[
                _txn(
                    type=TxnType.INTEREST,
                    amount=Decimal("50"),
                    description="SYNTHETIC MMF income reinvest",
                    route="av_unitized_fund",
                    activity_class="sweep_fund_income",
                )
            ]
        ),
    )
    bundle = _review(statement)
    he = next(
        row for row in bundle.rows if row.category == "tie_out_cash" and row.component == "he"
    )
    assert he.status == "info"
    assert Decimal(he.metric) == Decimal("0")
    assert Decimal(he.difference) == Decimal("-50")
    write_review(tmp_path, bundle, client_id="demo_audit", elapsed_s=0.1)
    table = (tmp_path / "review.md").read_text(encoding="utf-8")
    assert "| -50 |" in table or "| -50.00 |" in table


def test_tied_component_statement_does_not_false_fail() -> None:
    statement = _statement(
        reported_totals=ReportedTotals(
            txn_type_totals={
                "cash_summary_opening": Decimal("100"),
                "cash_summary_closing": Decimal("100"),
                "sweep_subtotal_opening": Decimal("40"),
                "sweep_subtotal_closing": Decimal("40"),
            }
        )
    )
    bundle = _review(statement)
    cash_rows = [row for row in bundle.rows if row.category == "tie_out_cash"]
    assert cash_rows
    assert all(row.status == "info" for row in cash_rows)
    assert not any(row.category == "tie_out_cash_aggregate" for row in bundle.rows)


def test_non_pershing_cash_summary_is_not_silent() -> None:
    statement = _statement(
        institution="Demo Broker",
        reported_totals=ReportedTotals(
            txn_type_totals={
                "cash_summary_opening": Decimal("100"),
                "cash_summary_closing": Decimal("140"),
            }
        ),
    )
    bundle = _review(statement)
    tie = [row for row in bundle.rows if row.category == "tie_out" and row.status == "fail"]
    assert len(tie) == 1
    assert Decimal(tie[0].difference) == Decimal("40.00")
    assert "not plugged" in tie[0].detail
    assert not any(row.category == "tie_out_cash" for row in bundle.rows)


def test_review_markdown_and_csv_cover_every_row(tmp_path: Path) -> None:
    from statement_pipeline.pipeline.review import ReviewBundle, ReviewRow

    bundle = ReviewBundle()
    bundle.add_error("synthetic export failed")
    bundle.rows.append(
        ReviewRow(
            "tie_out",
            "xxxx1001",
            "opening does not tie",
            status="fail",
            difference="5.00",
            metric="5.00",
        )
    )
    bundle.rows.append(
        ReviewRow(
            "low_ocr",
            "xxxx1001",
            "2 source refs below OCR confidence threshold",
            status="warn",
            metric="2",
        )
    )
    bundle.rows.append(
        ReviewRow("export_rows", "", "template slug bc", status="ok", metric="3")
    )
    bundle.rows.append(
        ReviewRow(
            category="tie_out_cash",
            account="xxxx0001",
            detail="HE residual kept",
            status="info",
            month="Jan-2026",
            component="he",
            summary_open="100",
            summary_close="100",
            signed_activity="50",
            difference="-50",
            classification="dreyfus_mmf_market_value",
            metric="0",
        )
    )
    write_review(tmp_path, bundle, client_id="demo_audit", elapsed_s=0.1)
    markdown = (tmp_path / "review.md").read_text(encoding="utf-8")
    assert "- Errors: 1" in markdown
    assert markdown.count("synthetic export failed") == 1
    assert "## Warnings" in markdown
    assert "## Export rows" in markdown
    assert "## Low OCR" in markdown
    assert "## Tie-out failures" in markdown
    assert "| -50 |" in markdown


def test_blank_required_mapped_column_is_reported_and_row_kept(tmp_path: Path) -> None:
    statement = _statement(
        institution="Demo Community Bank",
        statement_type=StatementType.BANK,
        export_context=AVExportContext(),
        reported_totals=ReportedTotals(
            opening_balance=Decimal("0"),
            closing_balance=Decimal("10.00"),
        ),
        pages=StatementPages(txns=[_txn(amount=Decimal("10.00"))]),
    )
    _count, issues = export_merged_workbook(
        "bc",
        [statement],
        PipelineConfig(),
        tmp_path / "bc_demo_audit.xlsx",
    )
    assert any("Entity *" in issue and "empty" in issue for issue in issues)
    workbook = load_workbook(tmp_path / "bc_demo_audit.xlsx")
    assert workbook["bc"].max_row == 2
    headers = [cell.value for cell in workbook["bc"][1]]
    amount_col = headers.index("Amount *") + 1
    assert workbook["bc"].cell(2, amount_col).value == 10


def test_routed_away_rows_are_not_reported_as_drops(tmp_path: Path) -> None:
    statement = _statement(
        institution="Demo Community Bank",
        statement_type=StatementType.BANK,
        reported_totals=ReportedTotals(
            opening_balance=Decimal("0"),
            closing_balance=Decimal("10.00"),
        ),
        pages=StatementPages(
            txns=[
                _txn(amount=Decimal("10.00")),
                _txn(
                    type=TxnType.BUY,
                    amount=Decimal("5.00"),
                    description="SYNTHETIC equity buy",
                    route="av_direct_equity_txn",
                ),
            ]
        ),
    )
    count, issues = export_merged_workbook(
        "bc",
        [statement],
        PipelineConfig(),
        tmp_path / "bc_demo_audit.xlsx",
    )
    assert count == 1
    assert not any("were not exported" in issue for issue in issues)
    assert not any("empty" in issue for issue in issues)


def test_empty_split_is_reported_instead_of_dropped_quietly() -> None:
    template = TemplateDef(
        id="split_demo",
        name="Split demo",
        pack="test",
        version="1.0.0",
        status=TemplateStatus.PUBLISHED,
        applies_to=AppliesTo(statement_type=StatementType.BANK),
        sheets=[
            SheetDef(
                name="Rows",
                row_source=RowSource.TXNS,
                columns=[
                    ColumnDef(
                        name="Item",
                        type=ColumnType.STRING,
                        mapping=SplitRule(
                            items=ConstRule(value=[]),
                            row=ConstRule(value="x"),
                        ),
                    )
                ],
            )
        ],
    )
    statement = _statement(
        institution="Demo Community Bank",
        statement_type=StatementType.BANK,
        pages=StatementPages(txns=[_txn()]),
    )
    sheet = template.sheets[0]
    exported = map_sheet_rows(statement, template, sheet)
    assert exported == []
    assert any(issue.code == "mapping_row_dropped" for issue in statement.pages.issues)
    audit = audit_mapped_sheet(statement, template, sheet, exported)
    assert any("were not exported" in issue for issue in audit)
    bundle = _review(statement)
    assert any(
        row.category == "mapping_row_dropped" and row.status == "fail" for row in bundle.rows
    )


def test_mapped_row_rejects_bad_date_and_decimal_without_removing_it() -> None:
    template = load_template("bank_cash_import", "1.0.0", templates_dir=ROOT / "templates")
    sheet = template.sheets[0]
    statement = _statement(
        institution="Demo Community Bank",
        statement_type=StatementType.BANK,
    )
    row = {
        "Date": "not-a-date",
        "Description": "SYNTHETIC",
        "Transaction Type": "Credit",
        "Amount": "12.00",
        "Currency": "USD",
        "Account": "DEMO",
    }
    issues = audit_mapped_sheet(statement, template, sheet, [row])
    assert any("not a valid date" in issue for issue in issues)
    assert any("expected a decimal" in issue for issue in issues)
    assert row["Amount"] == "12.00"
    missing = dict(row)
    del missing["Account"]
    missing_issues = audit_mapped_sheet(statement, template, sheet, [missing])
    assert any("missing columns Account" in issue for issue in missing_issues)
