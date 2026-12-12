"""Audit report for a single-statement run."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from statement_pipeline.clients.models import ClientConfig
from statement_pipeline.models import Statement, StatementType
from statement_pipeline.pipeline.component_tie_out import (
    canonical_pershing_export_tie_outs,
    classify_pershing_component_tie_outs,
)
from statement_pipeline.pipeline.review import ReviewBundle, build_review, write_review
from statement_pipeline.pipeline.tie_out import classify_pershing_cash_tie_out


def build_audit_markdown(
    statement: Statement,
    *,
    client: ClientConfig,
    review: ReviewBundle,
) -> str:
    lines = [
        "# Statement audit",
        "",
        f"- Source: `{statement.source_file}`",
        f"- Institution: {statement.institution}",
        f"- Period: {statement.period_start} → {statement.period_end}",
        "",
        "## Extraction issues",
    ]
    if not statement.pages.issues:
        lines.append("- None")
    else:
        for issue in statement.pages.issues:
            code = getattr(issue, "code", "unknown")
            msg = getattr(issue, "message", "")
            ref = getattr(issue, "source_ref", None)
            page = getattr(ref, "page", "?") if ref else "?"
            lines.append(f"- **{code}** (p.{page}): {msg}")
    lines.extend(["", "## Review rows (warn/fail)"])
    warn_rows = [r for r in review.rows if r.status in {"warn", "fail", "error"}]
    if not warn_rows:
        lines.append("- None")
    else:
        for row in warn_rows:
            lines.append(f"- **{row.category}** [{row.status}]: {row.detail}")
    if statement.statement_type == StatementType.BROKERAGE:
        lines.extend(["", "## Component tie-outs (export vs statement)"])
        try:
            canonical = {
                (c.component, c.mode): c for c in canonical_pershing_export_tie_outs(statement, client)
            }
            comps = classify_pershing_component_tie_outs(statement, client)
            for c in comps:
                tol = client.review.tie_out.tolerance if client.review else Decimal("0.01")
                status = "ok" if abs(c.unexplained_residual) <= tol else "FAIL"
                tag = " [canonical]" if (c.component, c.mode) in canonical else " [diagnostic]"
                lines.append(
                    f"- {c.component} {c.month}{tag}: unexplained residual "
                    f"{c.unexplained_residual} ({status}) — {c.detail}"
                )
        except Exception as exc:
            lines.append(
                f"- **FAIL** component tie-out raised {type(exc).__name__}: {exc}"
            )
        lines.extend(["", "## Cash tie-out"])
        cash = classify_pershing_cash_tie_out(statement, client)
        if cash is not None:
            lines.append(
                f"- Aggregate cash tie-out {cash.month}: status={cash.status} "
                f"unexplained={cash.unexplained_residual}"
            )
            lines.append(f"  {cash.detail}")
    return "\n".join(lines) + "\n"


def write_audit_artifacts(
    out_dir: Path,
    statement: Statement,
    *,
    client: ClientConfig,
    row_counts: dict[str, int],
) -> tuple[Path, Path]:
    review = build_review(
        client=client,
        statements=[statement],
        row_counts=row_counts,
        export_issues=[],
        discovery_errors=[],
        pipeline_errors=[],
        golden_dir=None,
    )
    write_review(out_dir, review, client_id=client.client_id, elapsed_s=0.0)
    audit_path = out_dir / "audit.md"
    audit_path.write_text(
        build_audit_markdown(statement, client=client, review=review), encoding="utf-8"
    )
    summary = {
        "issues": [
            {"code": getattr(i, "code", ""), "message": getattr(i, "message", "")}
            for i in statement.pages.issues
        ],
        "review_warn_count": sum(1 for r in review.rows if r.status == "warn"),
        "review_fail_count": sum(1 for r in review.rows if r.status == "fail"),
        "review_error_count": len(review.errors),
    }
    json_path = out_dir / "audit_summary.json"
    json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return audit_path, out_dir / "review.csv"