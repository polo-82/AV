"""Statement review report (review.md + review.csv)."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from statement_pipeline.clients.models import ClientConfig
from statement_pipeline.models import Statement, StatementType, TxnType
from statement_pipeline.pipeline.component_tie_out import (
    CashFlowSource,
    classify_pershing_component_tie_outs,
)
from statement_pipeline.pipeline.golden_inconsistent import collect_golden_inconsistent
from statement_pipeline.pipeline.tie_out import (
    cash_summary_rollforward,
    classify_pershing_cash_tie_out,
)
from statement_pipeline.pipeline.tie_out_missing import attribute_residual_missing_rows
from statement_pipeline.reference.av_secmaster import AvSecurityMaster, resolve_av_directory
from statement_pipeline.reference.de_snapshot_isin_review import (
    collect_de_isins_not_in_av_snapshot,
    summarize_de_isin_snapshot_gaps,
)
from statement_pipeline.reference.lookup_overlay import (
    load_lookup_overlay,
    overlay_index,
    resolve_default_overlay_path,
)
from statement_pipeline.reports.unmatched_securities import build_unmatched_securities_report
from statement_pipeline.validation import CheckConfig, ValidationContext, check_cash_rollforward

_REVIEW_ISSUE_CODES = frozenset(
    {
        "security_conflict",
        "unresolved_symbol",
        "isin_invalid",
        "isin_unverified",
        "cusip_invalid",
        "cusip_unverified",
        "unmapped_template_column",
        "mapping_row_dropped",
    }
)
_LOUD_ISSUE_CODES = frozenset({"unmapped_template_column", "mapping_row_dropped"})
_CSV_FIELDS = [
    "category",
    "account",
    "month",
    "component",
    "summary_open",
    "summary_close",
    "signed_activity",
    "difference",
    "classification",
    "detail",
    "status",
    "metric",
    "fund_name_source",
]
_CASH_TABLE_HEADER = (
    "| account | month | component | open | close | export_net | difference | "
    "unexplained | status | mode |"
)
_CASH_TABLE_RULE = "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"

_CASH_TYPES = frozenset(
    {
        TxnType.DEPOSIT,
        TxnType.WITHDRAWAL,
        TxnType.TRANSFER_IN,
        TxnType.TRANSFER_OUT,
        TxnType.INTEREST,
        TxnType.FEE,
    }
)


@dataclass
class ReviewRow:
    category: str
    account: str
    detail: str
    status: str = "ok"
    metric: str = ""
    month: str = ""
    summary_open: str = ""
    summary_close: str = ""
    signed_activity: str = ""
    difference: str = ""
    classification: str = ""
    component: str = ""
    fund_name_source: str = ""


@dataclass
class ReviewBundle:
    rows: list[ReviewRow] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def add_error(self, msg: str) -> None:
        self.errors.append(msg)
        self.rows.append(ReviewRow("error", "", msg, status="error"))

    def tie_out_statement(self, st: Statement) -> None:
        acct = st.export_context.account_number_masked or st.id
        opening = st.reported_totals.opening_balance
        closing = st.reported_totals.closing_balance
        if st.statement_type == StatementType.BANK and opening is not None and closing is not None:
            net = sum(
                (t.amount for t in st.pages.txns if t.type in _CASH_TYPES),
                start=Decimal("0"),
            )
            expected = opening + net
            tol = Decimal("0.01")
            ok = abs(expected - closing) <= tol
            review_gap = (expected - closing).quantize(Decimal("0.01"))
            self.rows.append(
                ReviewRow(
                    "tie_out",
                    acct,
                    f"opening {opening} + activity {net} = {expected}; closing {closing}",
                    status="ok" if ok else "fail",
                    metric=str(closing - expected),
                    difference=str(review_gap),
                )
            )
            roll = check_cash_rollforward(
                ValidationContext(
                    statement=st,
                    configs={"cash_rollforward": CheckConfig("cash_rollforward", tol)},
                )
            )
            if roll is not None and roll.diff is not None:
                canonical_gap = Decimal(roll.diff).quantize(Decimal("0.01"))
                if not roll.passed and (ok or canonical_gap != review_gap):
                    self.rows.append(
                        ReviewRow(
                            category="tie_out_cash_rollforward",
                            account=acct,
                            detail=(
                                (roll.message or "Cash rollforward does not tie")
                                + f"; canonical residual {roll.diff} (not plugged)"
                            ),
                            status="fail",
                            metric=roll.diff,
                            difference=roll.diff,
                        )
                    )
                elif roll.passed and not ok:
                    self.rows.append(
                        ReviewRow(
                            category="tie_out_cash_rollforward",
                            account=acct,
                            detail=(
                                "Canonical cash rollforward ties "
                                f"(expected {roll.expected}, actual {roll.actual}); "
                                "the tie-out row above uses a narrower cash-type set"
                            ),
                            status="info",
                            metric=roll.diff,
                            difference=roll.diff,
                        )
                    )
            return
        ctx = ValidationContext(statement=st, configs={})
        roll = check_cash_rollforward(ctx)
        if roll is not None:
            detail = roll.message or f"expected {roll.expected} actual {roll.actual}"
            self.rows.append(
                ReviewRow(
                    "tie_out",
                    acct,
                    detail,
                    status="ok" if roll.passed else "fail",
                )
            )
            return
        cash_open = st.reported_totals.txn_type_totals.get("cash_summary_opening")
        cash_close = st.reported_totals.txn_type_totals.get("cash_summary_closing")
        if cash_open is not None and cash_close is not None:
            if st.institution != "Pershing" or st.statement_type != StatementType.BROKERAGE:
                _append_unscoped_cash_summary(self, st, Decimal("0.01"))
            return
        if opening is not None and closing is not None:
            self.rows.append(
                ReviewRow(
                    "tie_out",
                    acct,
                    f"account open {opening}; close {closing} (no cash summary on statement)",
                    status="info",
                )
            )
            return
        self.rows.append(
            ReviewRow(
                "tie_out",
                acct,
                "reported opening/closing not present on statement",
                status="warn",
            )
        )

    def low_ocr(self, st: Statement) -> None:
        acct = st.export_context.account_number_masked or st.id
        low = 0
        for txn in st.pages.txns:
            if txn.source_ref.low_confidence:
                low += 1
        for holding in st.pages.holdings:
            if holding.source_ref.low_confidence:
                low += 1
        if low:
            self.rows.append(
                ReviewRow(
                    "low_ocr",
                    acct,
                    f"{low} source refs below OCR confidence threshold",
                    status="warn",
                    metric=str(low),
                )
            )


def _account_suffix(st: Statement, client: ClientConfig) -> str | None:
    masked = st.export_context.account_number_masked or ""
    for acct in client.accounts.values():
        if masked == acct.account_number_masked or masked.endswith(acct.account_suffix):
            return acct.account_suffix
    return None


def _append_unscoped_cash_summary(bundle: ReviewBundle, st: Statement, tol: Decimal) -> None:
    """Report a cash-summary residual when no component tie-out owns it."""
    rolled = cash_summary_rollforward(st)
    if rolled is None:
        return
    opening, closing, activity, residual = rolled
    acct = st.export_context.account_number_masked or st.id
    status = "fail" if abs(residual) > tol else "info"
    bundle.rows.append(
        ReviewRow(
            category="tie_out",
            account=acct,
            month=st.period_end.strftime("%b-%Y"),
            summary_open=str(opening),
            summary_close=str(closing),
            signed_activity=str(activity),
            difference=str(residual),
            detail=(
                f"cash summary open {opening} + activity {activity} vs close {closing}; "
                f"residual {residual} (no component tie-out; residual not plugged)"
            ),
            status=status,
            metric=str(residual),
        )
    )


def _append_cash_tie_out(bundle: ReviewBundle, st: Statement, client: ClientConfig) -> None:
    components = classify_pershing_component_tie_outs(st, client)
    if not components:
        totals = st.reported_totals.txn_type_totals
        if (
            st.institution == "Pershing"
            and st.statement_type == StatementType.BROKERAGE
            and totals.get("cash_summary_opening") is not None
            and totals.get("cash_summary_closing") is not None
        ):
            tol = client.review.tie_out.tolerance if client.review else Decimal("0.01")
            _append_unscoped_cash_summary(bundle, st, tol)
        return
    aggregate = classify_pershing_cash_tie_out(st, client)
    for comp in components:
        detail = comp.detail
        if comp.status == "fail" and client.review is not None:
            suffix = _account_suffix(st, client)
            tol = client.review.tie_out.tolerance
            if suffix and comp.component == "he" and abs(comp.unexplained_residual) > tol:
                attrib = attribute_residual_missing_rows(
                    st,
                    client,
                    account_suffix=suffix,
                    month=comp.month,
                    residual=comp.unexplained_residual,
                    tolerance=tol,
                    use_cache=True,
                )
                if attrib is not None:
                    summary = attrib[1]
                    detail = f"{detail}; explained_by_missing_rows: {summary}"
        bundle.rows.append(
            ReviewRow(
                category="tie_out_cash",
                account=comp.account,
                month=comp.month,
                component=comp.component,
                summary_open=str(comp.statement_open),
                summary_close=str(comp.statement_close),
                signed_activity=str(comp.export_net),
                difference=str(comp.statement_close - comp.statement_open - comp.export_net),
                classification=comp.mode,
                detail=detail,
                status=comp.status,
                metric=str(comp.unexplained_residual),
            )
        )
    try:
        golden_components = classify_pershing_component_tie_outs(
            st, client, source=CashFlowSource.GOLDEN
        )
    except Exception as exc:
        bundle.add_error(f"tie_out_cash_golden: {exc}")
        golden_components = []
    for comp in golden_components:
        bundle.rows.append(
            ReviewRow(
                category="tie_out_cash_golden",
                account=comp.account,
                month=comp.month,
                component=comp.component,
                summary_open=str(comp.statement_open),
                summary_close=str(comp.statement_close),
                signed_activity=str(comp.export_net),
                difference=str(comp.raw_residual),
                classification=comp.mode,
                detail=comp.detail,
                status=comp.status,
                metric=str(comp.unexplained_residual),
            )
        )
    if aggregate is not None:
        tol = client.review.tie_out.tolerance if client.review else Decimal("0.01")
        if abs(aggregate.difference) > tol:
            bundle.rows.append(
                ReviewRow(
                    category="tie_out_cash_aggregate",
                    account=aggregate.account,
                    month=aggregate.month,
                    summary_open=(
                        "" if aggregate.summary_open is None else str(aggregate.summary_open)
                    ),
                    summary_close=(
                        "" if aggregate.summary_close is None else str(aggregate.summary_close)
                    ),
                    signed_activity=str(aggregate.signed_activity),
                    difference=str(aggregate.difference),
                    classification=aggregate.classification,
                    detail=(
                        f"Aggregate cash rollforward residual {aggregate.difference} "
                        "(not plugged; component rows carry the canonical residual). "
                        f"{aggregate.detail}"
                    ),
                    status="warn",
                    metric=str(aggregate.unexplained_residual),
                )
            )


def build_review(
    *,
    client: ClientConfig,
    statements: list[Statement],
    row_counts: dict[str, int],
    export_issues: list[str],
    discovery_errors: list[str],
    pipeline_errors: list[str],
    golden_dir: Path | None,
) -> ReviewBundle:
    bundle = ReviewBundle()
    for msg in discovery_errors + pipeline_errors + export_issues:
        bundle.add_error(msg)
    unresolved_fund = 0
    for st in statements:
        bundle.tie_out_statement(st)
        _append_cash_tie_out(bundle, st, client)
        bundle.low_ocr(st)
        acct = st.export_context.account_number_masked or st.id
        for txn in st.pages.txns:
            if not txn.av_fund_name:
                continue
            bundle.rows.append(
                ReviewRow(
                    category="export_fund_name",
                    account=acct,
                    detail=txn.av_fund_name,
                    status="ok" if txn.av_fund_name_source else "warn",
                    metric=txn.av_fund_name_source or "unknown",
                    fund_name_source=txn.av_fund_name_source or "",
                )
            )
        unresolved_fund += sum(
            1 for i in st.pages.issues if getattr(i, "code", "") == "unresolved_fund_av_name"
        )
        for issue in st.pages.issues:
            code = getattr(issue, "code", "")
            if code not in _REVIEW_ISSUE_CODES:
                continue
            bundle.rows.append(
                ReviewRow(
                    category=code,
                    account=acct,
                    detail=issue.message,
                    status="fail" if code in _LOUD_ISSUE_CODES else "warn",
                    metric="1",
                )
            )
    if unresolved_fund:
        bundle.rows.append(
            ReviewRow(
                "unresolved_fund_av_name",
                "",
                f"{unresolved_fund} unitized/MMF rows without AV SecMaster export name",
                status="warn",
                metric=str(unresolved_fund),
            )
        )
    for slug, count in sorted(row_counts.items()):
        bundle.rows.append(
            ReviewRow(
                "export_rows",
                "",
                f"template slug {slug}",
                status="ok",
                metric=str(count),
            )
        )
    cusip_unv_suppressed = sum(
        int(st.reported_totals.row_counts.get("cusip_unverified_suppressed", 0))
        for st in statements
    )
    if cusip_unv_suppressed:
        bundle.rows.append(
            ReviewRow(
                "cusip_unverified_suppressed",
                "",
                (
                    f"{cusip_unv_suppressed} checksum-valid holdings CUSIPs absent from "
                    "SecMaster index (security resolved via ISIN/symbol; not in review.csv)"
                ),
                status="info",
                metric=str(cusip_unv_suppressed),
            )
        )
    if client.av_snapshot is not None and statements:
        try:
            isin_gaps = collect_de_isins_not_in_av_snapshot(statements, client=client)
            counts = summarize_de_isin_snapshot_gaps(isin_gaps)
            bundle.rows.append(
                ReviewRow(
                    "de_isin_not_in_av_snapshot",
                    "",
                    (
                        f"{counts['total']} distinct DE ISINs not in AV snapshot "
                        f"({counts['secmaster']} via SecMaster, "
                        f"{counts['unresolved_symbol']} unresolved_symbol)"
                    ),
                    status="info",
                    metric=str(counts["total"]),
                )
            )
            for gap in isin_gaps:
                if gap.resolver != "unresolved_symbol":
                    continue
                bundle.rows.append(
                    ReviewRow(
                        category="de_isin_unresolved",
                        account=gap.isin,
                        month=";".join(gap.months),
                        detail=gap.statement_name,
                        status="warn",
                        metric="unresolved_symbol",
                        classification=gap.resolver,
                    )
                )
        except Exception as exc:
            bundle.add_error(f"de_isin_snapshot_gaps: {exc}")
    if golden_dir is not None and golden_dir.is_dir():
        try:
            snapshot_dir = resolve_av_directory(client.av_secmaster_dir())
            snapshot_master = AvSecurityMaster(snapshot_dir)
            overlay_path = resolve_default_overlay_path(snapshot_dir)
            overlay = load_lookup_overlay(overlay_path) if overlay_path else None
            o_index = overlay_index(overlay.rows) if overlay else {}
            sec_rows = build_unmatched_securities_report(
                client,
                golden_dir=golden_dir,
                snapshot_master=snapshot_master,
                overlay_rows=o_index,
            )
            unmapped = sum(1 for r in sec_rows if r.get("current_match_status") != "exact")
            bundle.rows.append(
                ReviewRow(
                    "unmatched_securities",
                    "",
                    (
                        f"{unmapped} securities without exact SecMaster match "
                        f"(of {len(sec_rows)} seen)"
                    ),
                    status="warn" if unmapped else "ok",
                    metric=str(unmapped),
                )
            )
        except Exception as exc:
            bundle.add_error(f"unmatched_securities: {exc}")
        try:
            n_incon = len(collect_golden_inconsistent(repo_root=client.repo_root()))
            bundle.rows.append(
                ReviewRow(
                    "golden_inconsistent",
                    "",
                    f"{n_incon} documented golden vs statement-rule mismatches",
                    status="info" if n_incon else "ok",
                    metric=str(n_incon),
                )
            )
        except Exception as exc:
            bundle.add_error(f"golden_inconsistent: {exc}")
    return bundle


def unique_error_messages(bundle: ReviewBundle) -> list[str]:
    seen: list[str] = []
    for msg in bundle.errors:
        if msg not in seen:
            seen.append(msg)
    for row in bundle.rows:
        if row.status == "error" and row.detail not in seen:
            seen.append(row.detail)
    return seen


def _cash_table_row(row: ReviewRow) -> str:
    return (
        f"| {row.account} | {row.month} | {row.component} | {row.summary_open} | "
        f"{row.summary_close} | {row.signed_activity} | {row.difference} | {row.metric} | "
        f"{row.status} | {row.classification} |"
    )


def _markdown_section(markdown: str, heading: str) -> str:
    marker = f"## {heading}\n"
    start = markdown.find(marker)
    if start < 0:
        return ""
    body = markdown[start + len(marker) :]
    next_heading = body.find("\n## ")
    if next_heading < 0:
        return body
    return body[:next_heading]


def _csv_text(bundle: ReviewBundle) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=_CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    for row in bundle.rows:
        writer.writerow(
            {
                "category": row.category,
                "account": row.account,
                "month": row.month,
                "component": row.component,
                "summary_open": row.summary_open,
                "summary_close": row.summary_close,
                "signed_activity": row.signed_activity,
                "difference": row.difference,
                "classification": row.classification,
                "detail": row.detail,
                "status": row.status,
                "metric": row.metric,
                "fund_name_source": row.fund_name_source,
            }
        )
    return buffer.getvalue()


def review_omissions(bundle: ReviewBundle, markdown: str, csv_text: str) -> list[str]:
    """Return gaps where review.md or review.csv dropped a row the bundle recorded."""
    problems: list[str] = []
    header = csv_text.splitlines()[0] if csv_text else ""
    for name in _CSV_FIELDS:
        if name not in header.split(","):
            problems.append(f"review.csv missing column {name}")
    parsed = list(csv.DictReader(io.StringIO(csv_text)))
    if len(parsed) != len(bundle.rows):
        problems.append(
            f"review.csv has {len(parsed)} data rows; review bundle has {len(bundle.rows)}"
        )
    for row in bundle.rows:
        if not any(
            item.get("category") == row.category
            and item.get("status") == row.status
            and item.get("detail") == row.detail
            and item.get("difference") == row.difference
            for item in parsed
        ):
            problems.append(f"review.csv missing {row.category}/{row.status}: {row.detail}")
        if row.status != "error" and row.detail not in markdown:
            problems.append(f"review.md missing {row.status} row: {row.detail}")

    error_msgs = unique_error_messages(bundle)
    fails = [row for row in bundle.rows if row.status == "fail"]
    warns = [row for row in bundle.rows if row.status == "warn"]
    if f"- Errors: {len(error_msgs)}" not in markdown:
        problems.append("review.md error count does not match unique errors")
    if f"- Tie-out failures: {len(fails)}" not in markdown:
        problems.append("review.md tie-out failure count does not match fail rows")
    if f"- Warnings: {len(warns)}" not in markdown:
        problems.append("review.md warning count does not match warn rows")

    def require_section(heading: str, rows: list[ReviewRow], label: str) -> None:
        if not rows:
            return
        section = _markdown_section(markdown, heading)
        if not section:
            problems.append(f"review.md missing section {heading}")
            return
        for row in rows:
            if row.detail not in section:
                problems.append(f"review.md {label} section missing: {row.detail}")

    error_section = _markdown_section(markdown, "Errors")
    if error_msgs and not error_section:
        problems.append("review.md missing section Errors")
    for msg in error_msgs:
        if msg not in error_section:
            problems.append(f"review.md Errors section missing: {msg}")
    require_section("Tie-out failures", fails, "tie-out failure")
    require_section("Warnings", warns, "warning")
    require_section(
        "Export rows",
        [row for row in bundle.rows if row.category == "export_rows"],
        "export",
    )
    require_section(
        "Low OCR",
        [row for row in bundle.rows if row.category == "low_ocr"],
        "low OCR",
    )

    cash_tie = [row for row in bundle.rows if row.category == "tie_out_cash"]
    if cash_tie:
        section = _markdown_section(markdown, "Cash summary tie-out (Pershing)")
        if "difference" not in section:
            problems.append("cash tie-out table does not report difference")
        for row in cash_tie:
            if _cash_table_row(row) not in section:
                problems.append(
                    f"cash tie-out table missing {row.component} difference {row.difference}"
                )
    golden = [row for row in bundle.rows if row.category == "tie_out_cash_golden"]
    if golden:
        section = _markdown_section(markdown, "Cash summary tie-out (golden)")
        for row in golden:
            if _cash_table_row(row) not in section:
                problems.append(f"golden tie-out table missing {row.component}")
    return problems


def _render_cash_table(lines: list[str], heading: str, rows: list[ReviewRow]) -> None:
    if not rows:
        return
    lines.append(f"## {heading}")
    lines.append(_CASH_TABLE_HEADER)
    lines.append(_CASH_TABLE_RULE)
    for row in rows:
        lines.append(_cash_table_row(row))
    lines.append("")


def write_review(out_dir: Path, bundle: ReviewBundle, *, client_id: str, elapsed_s: float) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / "review.md"
    csv_path = out_dir / "review.csv"
    error_msgs = unique_error_messages(bundle)
    fails = [r for r in bundle.rows if r.status == "fail"]
    warns = [r for r in bundle.rows if r.status == "warn"]
    cash_tie = [r for r in bundle.rows if r.category == "tie_out_cash"]
    golden = [r for r in bundle.rows if r.category == "tie_out_cash_golden"]
    export_rows = [r for r in bundle.rows if r.category == "export_rows"]
    low_ocr = [r for r in bundle.rows if r.category == "low_ocr"]

    lines = [
        f"# Statement pipeline review — {client_id}",
        "",
        f"Generated: {datetime.now(UTC).isoformat(timespec='seconds')}",
        f"Elapsed: {elapsed_s:.2f}s",
        "",
        "## Summary",
        f"- Errors: {len(error_msgs)}",
        f"- Tie-out failures: {len(fails)}",
        f"- Warnings: {len(warns)}",
        "",
    ]
    if error_msgs:
        lines.append("## Errors")
        for err in error_msgs:
            lines.append(f"- {err}")
        lines.append("")
    if fails:
        lines.append("## Tie-out failures")
        for row in fails:
            lines.append(f"- **{row.account}** {row.month or ''}: {row.detail}")
        lines.append("")
    if warns:
        lines.append("## Warnings")
        for row in warns:
            lines.append(f"- **{row.category}** {row.account or '-'}: {row.detail}")
        lines.append("")
    _render_cash_table(lines, "Cash summary tie-out (Pershing)", cash_tie)
    _render_cash_table(lines, "Cash summary tie-out (golden)", golden)
    if export_rows:
        lines.append("## Export rows")
        for row in export_rows:
            lines.append(f"- {row.detail}: {row.metric}")
        lines.append("")
    if low_ocr:
        lines.append("## Low OCR")
        for row in low_ocr:
            lines.append(f"- **{row.account or '-'}**: {row.detail}")
        lines.append("")
    lines.append("## Details")
    for row in bundle.rows:
        if row.status == "error":
            continue
        lines.append(f"- [{row.category}] {row.account or '-'}: {row.detail} ({row.status})")
    markdown = "\n".join(lines) + "\n"
    csv_body = _csv_text(bundle)
    gaps = review_omissions(bundle, markdown, csv_body)
    if gaps:
        msg = "review export is incomplete: " + "; ".join(gaps)
        raise ValueError(msg)
    md_path.write_text(markdown, encoding="utf-8")
    csv_path.write_text(csv_body, encoding="utf-8")