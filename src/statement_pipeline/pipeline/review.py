"""Statement review report (review.md + review.csv)."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from statement_pipeline.clients.models import ClientConfig
from statement_pipeline.pipeline.golden_inconsistent import collect_golden_inconsistent
from statement_pipeline.models import Statement, StatementType, TxnType
from statement_pipeline.pipeline.component_tie_out import (
    CashFlowSource,
    classify_pershing_component_tie_outs,
)
from statement_pipeline.pipeline.tie_out import classify_pershing_cash_tie_out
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
from statement_pipeline.validation import ValidationContext, check_cash_rollforward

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
            self.rows.append(
                ReviewRow(
                    "tie_out",
                    acct,
                    f"opening {opening} + activity {net} = {expected}; closing {closing}",
                    status="ok" if ok else "fail",
                    metric=str(closing - expected),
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


def _append_cash_tie_out(bundle: ReviewBundle, st: Statement, client: ClientConfig) -> None:
    components = classify_pershing_component_tie_outs(st, client)
    if not components:
        return
    aggregate = classify_pershing_cash_tie_out(st, client)
    for comp in components:
        detail = comp.detail
        if comp.status == "fail" and client.review is not None:
            suffix = _account_suffix(st, client)
            tol = client.review.tie_out.tolerance
            if suffix and comp.component == "he" and abs(comp.unexplained_residual) > tol:
                attrib = attribute_residual_missing_rows(
                    client,
                    account_suffix=suffix,
                    month=comp.month,
                    residual=comp.unexplained_residual,
                    tolerance=tol,
                    use_cache=True,
                )
                if attrib is not None:
                    _refs, summary = attrib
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
    golden_components = classify_pershing_component_tie_outs(
        st, client, source=CashFlowSource.GOLDEN
    )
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
        _ = aggregate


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
            if code not in (
                "security_conflict",
                "unresolved_symbol",
                "isin_invalid",
                "isin_unverified",
                "cusip_invalid",
                "cusip_unverified",
            ):
                continue
            bundle.rows.append(
                ReviewRow(
                    category=code,
                    account=acct,
                    detail=issue.message,
                    status="warn",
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
                    f"{unmapped} securities without exact SecMaster match (of {len(sec_rows)} seen)",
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


def write_review(out_dir: Path, bundle: ReviewBundle, *, client_id: str, elapsed_s: float) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / "review.md"
    csv_path = out_dir / "review.csv"
    errors = [r for r in bundle.rows if r.status == "error"]
    fails = [r for r in bundle.rows if r.status == "fail"]
    cash_tie = [r for r in bundle.rows if r.category == "tie_out_cash"]
    warns = [r for r in bundle.rows if r.status == "warn"]

    lines = [
        f"# Statement pipeline review — {client_id}",
        "",
        f"Generated: {datetime.now(UTC).isoformat(timespec='seconds')}",
        f"Elapsed: {elapsed_s:.2f}s",
        "",
        "## Summary",
        f"- Errors: {len(errors) + len(bundle.errors)}",
        f"- Tie-out failures: {len(fails)}",
        f"- Warnings: {len(warns)}",
        "",
    ]
    if bundle.errors or errors:
        lines.append("## Errors")
        for err in bundle.errors:
            lines.append(f"- {err}")
        for err_row in errors:
            lines.append(f"- {err_row.detail}")
        lines.append("")
    if fails:
        lines.append("## Tie-out failures")
        for r in fails:
            lines.append(f"- **{r.account}** {r.month or ''}: {r.detail}")
        lines.append("")
    if cash_tie:
        lines.append("## Cash summary tie-out (Pershing)")
        lines.append(
            "| account | month | component | open | close | export_net | residual | status | mode |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for r in cash_tie:
            lines.append(
                f"| {r.account} | {r.month} | {r.component} | {r.summary_open} | {r.summary_close} | "
                f"{r.signed_activity} | {r.metric} | {r.status} | {r.classification} |"
            )
        lines.append("")
    lines.append("## Details")
    for r in bundle.rows:
        if r.status == "error":
            continue
        lines.append(f"- [{r.category}] {r.account or '-'}: {r.detail} ({r.status})")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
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
            ],
            lineterminator="\n",
        )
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