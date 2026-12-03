"""Append-only JSON run records, idempotent on input hash."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from statement_pipeline.models import (
    Run,
    RunInput,
    RunStatus,
    StageResult,
    Statement,
    ValidationCheckResult,
)
from statement_pipeline.validation import any_check_failed, run_validation

DEFAULT_RUNS_DIR = Path("runs")


def _run_filename(source_sha256: str, run_id: str) -> str:
    return f"{source_sha256}_{run_id}.json"


def find_existing_run(runs_dir: Path, source_sha256: str) -> Run | None:
    """Return an existing successful validation run for the same content hash, if any."""
    if not runs_dir.is_dir():
        return None
    pattern = f"{source_sha256}_*.json"
    candidates = sorted(runs_dir.glob(pattern))
    for path in candidates:
        data = json.loads(path.read_text(encoding="utf-8"))
        run = Run.model_validate(data)
        if run.inputs.source_sha256 == source_sha256:
            return run
    return None


def derive_run_status(
    validation_results: list[ValidationCheckResult],
) -> RunStatus:
    if any_check_failed(validation_results):
        return RunStatus.NEEDS_REVIEW
    return RunStatus.OK


def execute_validation_run(
    statement: Statement,
    *,
    runs_dir: Path | None = None,
    idempotent: bool = True,
) -> Run:
    directory = runs_dir or DEFAULT_RUNS_DIR
    directory.mkdir(parents=True, exist_ok=True)

    if idempotent:
        existing = find_existing_run(directory, statement.source_sha256)
        if existing is not None and existing.status in (RunStatus.OK, RunStatus.NEEDS_REVIEW):
            return existing

    started = datetime.now(UTC)
    validation_results = run_validation(statement)
    status = derive_run_status(validation_results)
    finished = datetime.now(UTC)
    run_id = str(uuid.uuid4())

    run = Run(
        run_id=run_id,
        started_at=started,
        finished_at=finished,
        inputs=RunInput(
            source_file=statement.source_file,
            source_sha256=statement.source_sha256,
            statement_id=statement.id,
        ),
        stage_results=[
            StageResult(
                stage="validate",
                status=status,
                detail=(
                    f"{sum(1 for r in validation_results if r.passed)}"
                    f"/{len(validation_results)} checks passed"
                ),
            )
        ],
        validation_results=validation_results,
        status=status,
        notes=[],
    )

    out_path = directory / _run_filename(statement.source_sha256, run_id)
    if not out_path.exists():
        out_path.write_text(
            json.dumps(run.model_dump(mode="json"), indent=2, sort_keys=True),
            encoding="utf-8",
        )
    return run


def format_run_summary(run: Run) -> str:
    lines = [
        f"Run {run.run_id}",
        f"  Status: {run.status.value}",
        f"  Input: {run.inputs.source_file} ({run.inputs.source_sha256[:12]}…)",
        f"  Checks: {sum(1 for r in run.validation_results if r.passed)}"
        f"/{len(run.validation_results)} passed",
        "",
    ]
    for check in run.validation_results:
        mark = "PASS" if check.passed else "FAIL"
        line = f"  [{mark}] {check.check_id}"
        if check.expected is not None:
            line += f"  expected={check.expected}"
        if check.actual is not None:
            line += f"  actual={check.actual}"
        if not check.passed and check.diff:
            line += f"  diff={check.diff}"
        if not check.passed and check.message:
            line += f"  — {check.message}"
        lines.append(line)
    return "\n".join(lines)