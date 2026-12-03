"""Single-statement orchestration entry point."""

from __future__ import annotations

import shutil
import time
import uuid
from pathlib import Path

from statement_pipeline.app.audit import write_audit_artifacts
from statement_pipeline.app.bundle import write_zip
from statement_pipeline.app.client_resolve import resolve_account_key, resolve_client_config
from statement_pipeline.app.detect import detect_custodian
from statement_pipeline.app.exports import write_av_import_workbooks
from statement_pipeline.app.extract_workbook import write_extracted_workbook
from statement_pipeline.app.generic import write_generic_preview
from statement_pipeline.app.types import StatementRunRequest, StatementRunResult
from statement_pipeline.av_snapshot.storage import load_snapshot
from statement_pipeline.cache.statement_cache import load_or_extract_statement
from statement_pipeline.pipeline.config import PipelineConfig
from statement_pipeline.pipeline.extract import extractor_for_account


def _repo_root(request: StatementRunRequest) -> Path:
    return request.repo_root or Path(__file__).resolve().parents[3]


def _default_run_dir(request: StatementRunRequest) -> Path:
    root = _repo_root(request)
    base = request.run_dir or (root / ".statement_app_runs")
    run_id = uuid.uuid4().hex[:12]
    out = base / run_id
    out.mkdir(parents=True, exist_ok=True)
    dest = out / request.path.name
    if request.path.resolve() != dest.resolve():
        shutil.copy2(request.path, dest)
    return out


def run_statement(request: StatementRunRequest) -> StatementRunResult:
    started = time.perf_counter()
    detection = detect_custodian(request.path)
    out_dir = _default_run_dir(request)
    stored_pdf = out_dir / request.path.name
    artifacts: dict[str, Path] = {"input": stored_pdf}
    errors: list[str] = []
    info: list[str] = [detection.message]
    warnings: list[str] = []

    if not detection.extractor_available:
        generic = write_generic_preview(out_dir, stored_pdf)
        artifacts["generic_pages.txt"] = generic
        write_zip(out_dir / "outputs.zip", artifacts)
        return StatementRunResult(
            status="unsupported",
            detection=detection,
            output_dir=out_dir,
            zip_path=out_dir / "outputs.zip",
            artifacts=artifacts,
            info=info,
            errors=errors,
            warnings=warnings,
            elapsed_seconds=time.perf_counter() - started,
        )

    try:
        client = resolve_client_config(
            client_id=request.client_id,
            detection=detection,
            repo_root=request.repo_root,
        )
        account_key = resolve_account_key(
            client, account_key=request.account_key, detection=detection
        )
    except (FileNotFoundError, ValueError) as exc:
        errors.append(str(exc))
        return StatementRunResult(
            status="error",
            detection=detection,
            output_dir=out_dir,
            artifacts=artifacts,
            info=info,
            errors=errors,
            warnings=warnings,
            elapsed_seconds=time.perf_counter() - started,
        )

    root = _repo_root(request)
    if client.av_snapshot is not None and load_snapshot(client.client_id, root) is None:
        warnings.append(
            f"{client.client_id} AV snapshot is not on disk "
            f"(clients/{client.client_id}/reference/av_snapshot/ is gitignored). "
            "DE export symbols may use statement exchange codes until you "
            "import snapshot.json via `uv run statement-pipeline av-snapshot import`."
        )

    cache_dir = out_dir / "cache"
    try:
        extract_fn = extractor_for_account(client, account_key)
        statement = load_or_extract_statement(
            stored_pdf,
            extract_fn,
            cache_dir=cache_dir,
            use_cache=False,
        )
    except Exception as exc:
        errors.append(f"extract failed: {exc}")
        return StatementRunResult(
            status="error",
            detection=detection,
            output_dir=out_dir,
            artifacts=artifacts,
            info=info,
            errors=errors,
            warnings=warnings,
            elapsed_seconds=time.perf_counter() - started,
        )

    extracted_path = out_dir / "extracted.xlsx"
    write_extracted_workbook(extracted_path, statement)
    artifacts["extracted.xlsx"] = extracted_path

    pipeline = client.pipeline or PipelineConfig()
    av_paths, row_counts, export_issues = write_av_import_workbooks(
        out_dir, statement, pipeline, client_id=client.client_id
    )
    artifacts.update({f"av_{k}": v for k, v in av_paths.items()})
    warnings.extend(export_issues)

    audit_md, review_csv = write_audit_artifacts(
        out_dir, statement, client=client, row_counts=row_counts
    )
    artifacts["audit.md"] = audit_md
    artifacts["review.csv"] = review_csv

    zip_path = out_dir / "outputs.zip"
    write_zip(zip_path, artifacts)

    return StatementRunResult(
        status="ok",
        detection=detection,
        statement=statement,
        output_dir=out_dir,
        zip_path=zip_path,
        artifacts=artifacts,
        info=info,
        errors=errors,
        warnings=warnings,
        elapsed_seconds=time.perf_counter() - started,
    )