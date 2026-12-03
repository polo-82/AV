"""Disk cache for extracted statements (one PDF in memory at a time)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from statement_pipeline.extractors.pdf_util import sha256_file
from statement_pipeline.models import Statement
from statement_pipeline.validation import CheckConfig, run_validation

DEFAULT_CACHE_DIR = Path(".statement_cache") / "statements"


def _cache_path(pdf: Path, cache_dir: Path) -> Path:
    digest = sha256_file(pdf)
    return cache_dir / f"{digest}.json"


def load_or_extract_statement(
    pdf: Path,
    extract_fn: Callable[[Path], Statement],
    *,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    use_cache: bool = True,
) -> Statement:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = _cache_path(pdf, cache_dir)
    if use_cache and path.is_file():
        return Statement.model_validate_json(path.read_text(encoding="utf-8"))
    statement = extract_fn(pdf)
    run_validation(
        statement,
        {
            "ocr_confidence": CheckConfig("ocr_confidence", enabled=False),
            "av_secmaster_staleness": CheckConfig("av_secmaster_staleness", enabled=False),
        },
    )
    path.write_text(statement.model_dump_json(), encoding="utf-8")
    return statement


def iter_statement_pdfs(
    pdfs: list[tuple[str, Path]],
    extract_fn: Callable[[Path], Statement],
    *,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    use_cache: bool = True,
) -> Iterator[Statement]:
    for _month, pdf in pdfs:
        if not pdf.is_file():
            continue
        try:
            yield load_or_extract_statement(
                pdf,
                extract_fn,
                cache_dir=cache_dir,
                use_cache=use_cache,
            )
        except (ValueError, OSError, json.JSONDecodeError):
            continue


def map_pdf_batch_to_rows(
    pdfs: list[tuple[str, Path]],
    extract_fn: Callable[[Path], Statement],
    template_id: str,
    *,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    use_cache: bool = True,
) -> list[dict[str, Any]]:
    from statement_pipeline.templates.mapping import map_sheet_rows
    from statement_pipeline.templates.registry import load_template

    template = load_template(template_id, "1.0.0", allow_draft=True)
    sheet = template.sheets[0]
    rows: list[dict[str, Any]] = []
    for statement in iter_statement_pdfs(
        pdfs,
        extract_fn,
        cache_dir=cache_dir,
        use_cache=use_cache,
    ):
        rows.extend(map_sheet_rows(statement, template, sheet))
    return rows