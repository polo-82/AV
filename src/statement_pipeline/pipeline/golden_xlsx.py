"""Optional golden workbook helpers (no bundled expected workbooks in public repo)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from statement_pipeline.clients.models import ClientConfig

HE_EXPECTED: Path | None = None
BC_EXPECTED: Path | None = None
DE_EXPECTED: Path | None = None


def comparison_cutoff(
    _client: ClientConfig,
    *,
    account_suffix: str,
    export: str,
    expected_path: Path | None,
    expected_sheet: str,
) -> date | None:
    return None


def golden_he_net(_suffix: str, _month: str) -> Decimal:
    msg = "golden HE workbook not bundled in public repository"
    raise FileNotFoundError(msg)


def golden_bc_net(_suffix: str, _month: str) -> Decimal:
    msg = "golden BC workbook not bundled in public repository"
    raise FileNotFoundError(msg)


def golden_de_cash_net(_suffix: str, _month: str) -> Decimal:
    return Decimal("0")


def golden_he_opening_contribution(
    _suffix: str, _month: str, *, mmf_open: Decimal, tol: Decimal = Decimal("0.01")
) -> Decimal:
    return Decimal("0")
