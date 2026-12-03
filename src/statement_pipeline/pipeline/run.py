"""Run client pipeline: discover → extract → export → review."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from statement_pipeline.clients.loader import load_client_config
from statement_pipeline.clients.models import ClientConfig
from statement_pipeline.models import Statement
from statement_pipeline.pipeline.config import DEFAULT_EXPORTS, PipelineConfig
from statement_pipeline.pipeline.discover import discover_statements
from statement_pipeline.pipeline.export_batch import export_merged_workbook
from statement_pipeline.pipeline.extract import extract_statement
from statement_pipeline.pipeline.review import build_review, write_review


@dataclass
class PipelineRunResult:
    out_dir: Path
    outputs: dict[str, Path] = field(default_factory=dict)
    statements: list[Statement] = field(default_factory=list)
    row_counts: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    elapsed_seconds: float = 0.0
    review_path: Path | None = None


def _pipeline_config(client: ClientConfig) -> PipelineConfig:
    if client.pipeline is not None:
        return client.pipeline
    return PipelineConfig(exports=dict(DEFAULT_EXPORTS))


def run_client_pipeline(
    client_id: str,
    input_dir: Path,
    out_dir: Path,
    *,
    repo_root: Path | None = None,
    cache_dir: Path | None = None,
    use_cache: bool = True,
    golden_dir: Path | None = None,
) -> PipelineRunResult:
    started = time.perf_counter()
    root = repo_root or Path.cwd()
    client = load_client_config(client_id, repo_root=root)
    pipeline = _pipeline_config(client)
    cache = cache_dir or (root / ".statement_cache" / "statements")
    discoveries, discovery_errors = discover_statements(input_dir, client, pipeline)
    statements: list[Statement] = []
    pipeline_errors: list[str] = []
    seen_sha: set[str] = set()

    for item in sorted(discoveries, key=lambda d: (str(d.path), d.account_key)):
        if not item.path.is_file():
            pipeline_errors.append(f"{item.path}: file missing")
            continue
        try:
            st = extract_statement(
                item.path,
                client,
                item.account_key,
                cache_dir=cache,
                use_cache=use_cache,
            )
        except Exception as exc:
            pipeline_errors.append(f"{item.path}: extract failed: {exc}")
            continue
        if st.source_sha256 in seen_sha:
            continue
        seen_sha.add(st.source_sha256)
        statements.append(st)

    out_dir.mkdir(parents=True, exist_ok=True)
    export_issues: list[str] = []
    outputs: dict[str, Path] = {}
    row_counts: dict[str, int] = {}

    for slug in sorted(pipeline.exports):
        out_path = out_dir / f"{slug}_{client_id}.xlsx"
        try:
            count, issues = export_merged_workbook(slug, statements, pipeline, out_path)
            row_counts[slug] = count
            outputs[slug] = out_path
            export_issues.extend(issues)
        except KeyError as exc:
            pipeline_errors.append(str(exc))
        except Exception as exc:
            pipeline_errors.append(f"{slug} export: {exc}")

    golden = golden_dir or (root / "golden" / f"{client_id}_2026")

    elapsed = time.perf_counter() - started
    review = build_review(
        client=client,
        statements=statements,
        row_counts=row_counts,
        export_issues=export_issues,
        discovery_errors=discovery_errors,
        pipeline_errors=pipeline_errors,
        golden_dir=golden if golden.is_dir() else None,
    )
    write_review(out_dir, review, client_id=client_id, elapsed_s=elapsed)

    return PipelineRunResult(
        out_dir=out_dir,
        outputs=outputs,
        statements=statements,
        row_counts=row_counts,
        errors=discovery_errors + pipeline_errors + export_issues + review.errors,
        elapsed_seconds=elapsed,
        review_path=out_dir / "review.md",
    )