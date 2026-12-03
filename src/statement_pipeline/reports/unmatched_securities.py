"""Unmatched securities report (requires client PDFs and reference inputs)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def build_unmatched_securities_report(
    *,
    client_id: str,
    repo_root: Path,
    golden_dir: Path | None = None,
) -> list[dict[str, Any]]:
    return []