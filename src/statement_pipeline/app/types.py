"""Request/result types for the statement app."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from statement_pipeline.app.tax_lot import TaxLotTieOut
from statement_pipeline.models import Statement


@dataclass(frozen=True)
class StatementRunRequest:
    path: Path
    client_id: str | None = None
    account_key: str | None = None
    repo_root: Path | None = None
    run_dir: Path | None = None


@dataclass(frozen=True)
class CustodianDetection:
    custodian: str
    extractor_id: str | None
    extractor_available: bool
    message: str
    account_suffix_hint: str | None = None


@dataclass
class StatementRunResult:
    status: Literal["ok", "unsupported", "error"]
    detection: CustodianDetection
    statement: Statement | None = None
    output_dir: Path = field(default_factory=Path)
    zip_path: Path | None = None
    artifacts: dict[str, Path] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    elapsed_seconds: float = 0.0


@dataclass(frozen=True)
class TaxLotRunRequest:
    path: Path
    repo_root: Path | None = None
    run_dir: Path | None = None
    av_secmaster_dir: Path | None = None


@dataclass
class TaxLotRunResult:
    status: Literal["ok", "error"]
    statement: Statement | None = None
    output_dir: Path = field(default_factory=Path)
    zip_path: Path | None = None
    artifacts: dict[str, Path] = field(default_factory=dict)
    tie_out: TaxLotTieOut | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    elapsed_seconds: float = 0.0