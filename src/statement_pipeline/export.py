"""Validation + export pipeline with run records."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from statement_pipeline.models import Run, RunInput, RunStatus, StageResult, Statement
from statement_pipeline.runs import DEFAULT_RUNS_DIR, derive_run_status, format_run_summary
from statement_pipeline.templates.mapping import MappingError
from statement_pipeline.templates.registry import (
    TemplateNotPublishedError,
    load_template,
)
from statement_pipeline.templates.writer import export_statement
from statement_pipeline.validation import run_validation


class ExportError(Exception):
    pass


def execute_export(
    statement: Statement,
    *,
    template_id: str,
    template_version: str | None,
    out_path: Path,
    templates_dir: Path | None = None,
    runs_dir: Path | None = None,
    allow_draft: bool = False,
) -> Run:
    directory = runs_dir or DEFAULT_RUNS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    started = datetime.now(UTC)

    try:
        template = load_template(
            template_id,
            template_version,
            templates_dir=templates_dir,
            allow_draft=allow_draft,
        )
    except TemplateNotPublishedError as exc:
        raise exc
    except Exception as exc:
        raise ExportError(str(exc)) from exc

    validation_results = run_validation(statement)
    validation_status = derive_run_status(validation_results)

    notes: list[str] = []
    export_status = RunStatus.OK
    export_detail = "export completed"

    try:
        export_statement(statement, template, out_path)
        if validation_status == RunStatus.NEEDS_REVIEW:
            notes.append("export written while validation status is needs_review")
    except (MappingError, ValueError) as exc:
        export_status = RunStatus.FAILED
        export_detail = str(exc)
        notes.append(f"export failed: {exc}")

    finished = datetime.now(UTC)
    run_id = str(uuid.uuid4())
    overall = validation_status
    if export_status == RunStatus.FAILED:
        overall = RunStatus.FAILED
    elif validation_status == RunStatus.NEEDS_REVIEW:
        overall = RunStatus.NEEDS_REVIEW

    run = Run(
        run_id=run_id,
        started_at=started,
        finished_at=finished,
        inputs=RunInput(
            source_file=statement.source_file,
            source_sha256=statement.source_sha256,
            statement_id=statement.id,
            template_id=template.id,
            template_version=template.version,
            output_file=str(out_path),
        ),
        stage_results=[
            StageResult(
                stage="validate",
                status=validation_status,
                detail=(
                    f"{sum(1 for r in validation_results if r.passed)}"
                    f"/{len(validation_results)} checks passed"
                ),
            ),
            StageResult(stage="export", status=export_status, detail=export_detail),
        ],
        validation_results=validation_results,
        status=overall,
        notes=notes,
    )

    out_record = directory / f"{statement.source_sha256}_{run_id}.json"
    out_record.write_text(
        json.dumps(run.model_dump(mode="json"), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return run


def format_export_summary(run: Run) -> str:
    lines = [format_run_summary(run)]
    if run.inputs.output_file:
        lines.append(f"  Output: {run.inputs.output_file}")
    if run.inputs.template_id:
        lines.append(
            f"  Template: {run.inputs.template_id} v{run.inputs.template_version or '?'}"
        )
    for note in run.notes:
        lines.append(f"  Note: {note}")
    export_stage = next((s for s in run.stage_results if s.stage == "export"), None)
    if export_stage is not None:
        lines.append(f"  Export stage: {export_stage.status.value} ({export_stage.detail})")
    return "\n".join(lines)