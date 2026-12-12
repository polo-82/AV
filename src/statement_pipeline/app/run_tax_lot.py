"""Tax-lot master flow (Excel or JPM custodian text in)."""

from __future__ import annotations

import shutil
import time
import uuid
from decimal import Decimal
from pathlib import Path

from statement_pipeline.app.bundle import write_zip
from statement_pipeline.app.tax_lot import TaxLotTieOut, write_tax_lot_master
from statement_pipeline.app.types import TaxLotRunRequest, TaxLotRunResult
from statement_pipeline.extractors.excel_taxlot import extract_excel_taxlot_statement
from statement_pipeline.extractors.jpm_taxlot import extract_jpm_taxlot_statement
from statement_pipeline.reference.av_secmaster import resolve_av_directory


def _repo_root(request: TaxLotRunRequest) -> Path:
    return request.repo_root or Path(__file__).resolve().parents[3]


def _default_run_dir(request: TaxLotRunRequest) -> Path:
    root = _repo_root(request)
    base = request.run_dir or (root / ".statement_app_runs" / "tax_lot")
    run_id = uuid.uuid4().hex[:12]
    out = base / run_id
    out.mkdir(parents=True, exist_ok=True)
    dest = out / request.path.name
    if request.path.resolve() != dest.resolve():
        shutil.copy2(request.path, dest)
    return out


def _extract_statement(request: TaxLotRunRequest, stored: Path):
    suffix = stored.suffix.lower()
    if suffix in {".xlsx", ".xlsm", ".xls"}:
        return extract_excel_taxlot_statement(stored)
    if suffix == ".txt":
        root = _repo_root(request)
        av_dir = request.av_secmaster_dir
        if av_dir is None:
            msg = "Set av_secmaster_dir on the tax-lot request or in client reference_inputs"
            raise ValueError(msg)
        return extract_jpm_taxlot_statement(stored, av_directory=av_dir)
    msg = f"Unsupported tax-lot input type: {stored.suffix}"
    raise ValueError(msg)


def run_tax_lot(request: TaxLotRunRequest) -> TaxLotRunResult:
    started = time.perf_counter()
    out_dir = _default_run_dir(request)
    stored = out_dir / request.path.name
    artifacts: dict[str, Path] = {"input": stored}
    errors: list[str] = []
    warnings: list[str] = []
    tie: TaxLotTieOut | None = None

    try:
        statement = _extract_statement(request, stored)
    except Exception as exc:
        errors.append(f"extract failed: {exc}")
        return TaxLotRunResult(
            status="error",
            output_dir=out_dir,
            artifacts=artifacts,
            errors=errors,
            warnings=warnings,
            elapsed_seconds=time.perf_counter() - started,
        )

    master_path = out_dir / "tax_lot_master.xlsx"
    _, tie = write_tax_lot_master(master_path, statement)
    artifacts["tax_lot_master.xlsx"] = master_path
    if tie and tie.residual is not None and abs(tie.residual) > Decimal("0.01"):
        warnings.append(f"Tax-lot MV residual vs source total: {tie.residual}")
    if tie and tie.source_total_missing:
        warnings.append(
            "Tax-lot tie-out expected total is missing; residual was not plugged to zero"
        )

    zip_path = out_dir / "tax_lot_outputs.zip"
    write_zip(zip_path, artifacts)

    return TaxLotRunResult(
        status="ok",
        statement=statement,
        output_dir=out_dir,
        zip_path=zip_path,
        artifacts=artifacts,
        tie_out=tie,
        errors=errors,
        warnings=warnings,
        elapsed_seconds=time.perf_counter() - started,
    )