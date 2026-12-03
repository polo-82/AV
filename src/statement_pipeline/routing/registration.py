"""Pending exports for routes whose template YAML is not registered yet."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from statement_pipeline.models import ExtractionIssue, Statement
from statement_pipeline.templates.registry import TemplateNotFoundError, find_template_path


def template_is_registered(template_id: str, templates_dir: Path | None = None) -> bool:
    try:
        find_template_path(template_id, None, templates_dir=templates_dir)
        return True
    except TemplateNotFoundError:
        return False


def attach_pending_export_metadata(
    statement: Statement,
    *,
    templates_dir: Path | None = None,
) -> None:
    """Record extraction issues and counts for txns targeting unregistered templates."""
    pending: Counter[str] = Counter()
    issues = list(statement.pages.issues)
    for txn in statement.pages.txns:
        if template_is_registered(txn.route, templates_dir=templates_dir):
            continue
        pending[txn.route] += 1
        activity = txn.activity_class or "unknown"
        issues.append(
            ExtractionIssue(
                code="template_not_registered",
                message=(
                    f"template not registered: {txn.route} "
                    f"(activity_class={activity})"
                ),
                source_ref=txn.source_ref,
            )
        )
    statement.pages.issues = issues
    if pending:
        statement.reported_totals.pending_export_by_template = dict(pending)