"""Detect AV module from export filename and workbook."""

from __future__ import annotations

import re
from pathlib import Path

from statement_pipeline.av_snapshot.models import AvModule
from statement_pipeline.clients.av_snapshot_config import AvSnapshotSettings

DEFAULT_FILENAME_PATTERNS: tuple[tuple[str, AvModule], ...] = (
    ("BankCash", AvModule.BC),
    ("Stocks", AvModule.DE),
    ("UnitizedFunds", AvModule.HE),
    ("EquityMutualFunds", AvModule.MF),
    ("ManagedAccounts", AvModule.PMS),
)

_SHEET_MODULE: dict[str, AvModule] = {
    "bc": AvModule.BC,
    "de": AvModule.DE,
    "he": AvModule.HE,
    "mf": AvModule.MF,
    "pms": AvModule.PMS,
}


def detect_module(
    path: Path,
    sheet_names: list[str],
    settings: AvSnapshotSettings | None = None,
) -> AvModule:
    patterns: list[tuple[re.Pattern[str], AvModule]] = []
    if settings and settings.filename_patterns:
        for item in settings.filename_patterns:
            patterns.append((re.compile(item.pattern, re.I), AvModule(item.module)))
    else:
        for text, module in DEFAULT_FILENAME_PATTERNS:
            patterns.append((re.compile(text, re.I), module))

    for pattern, module in patterns:
        if pattern.search(path.name):
            return module
    if len(sheet_names) == 1 and sheet_names[0].lower() in _SHEET_MODULE:
        return _SHEET_MODULE[sheet_names[0].lower()]
    msg = (
        f"cannot detect AV module for {path.name!r} (sheets={sheet_names}); "
        f"configure av_snapshot.filename_patterns in client config or use a known sheet name "
        f"({', '.join(sorted(_SHEET_MODULE))})"
    )
    raise ValueError(msg)