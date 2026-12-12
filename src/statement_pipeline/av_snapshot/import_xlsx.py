"""Import AV transaction-list xlsx exports into AvSnapshot."""

from __future__ import annotations

import shutil
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

from openpyxl import load_workbook

from statement_pipeline.av_snapshot.detect import detect_module
from statement_pipeline.av_snapshot.headers import (
    module_template,
    validate_headers,
    validate_row_cells,
)
from statement_pipeline.av_snapshot.models import (
    AvModule,
    AvSnapshot,
    AvSnapshotFile,
    AvTransaction,
)
from statement_pipeline.av_snapshot.row_map import account_suffix_from_txn, row_to_av_transaction
from statement_pipeline.clients.av_snapshot_config import AvSnapshotSettings
from statement_pipeline.extractors.pdf_util import sha256_file


def _read_sheet_rows(path: Path, sheet_name: str) -> tuple[list[str], list[dict[str, Any]]]:
    wb = load_workbook(path, data_only=True)
    if sheet_name not in wb.sheetnames:
        wb.close()
        msg = (
            f"{path.name}: workbook has sheets {wb.sheetnames!r}; "
            f"expected sheet {sheet_name!r}"
        )
        raise ValueError(msg)
    ws = wb[sheet_name]
    raw_headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    headers: list[str] = [str(h) if h is not None else "" for h in raw_headers]
    rows: list[dict[str, Any]] = []
    for r in range(2, ws.max_row + 1):
        row = {headers[i]: ws.cell(r, i + 1).value for i in range(len(headers))}
        if all(v is None or str(v).strip() == "" for v in row.values()):
            continue
        rows.append(cast(dict[str, Any], row))
    wb.close()
    return headers, rows


def import_workbook(
    path: Path,
    *,
    av_settings: AvSnapshotSettings | None = None,
) -> tuple[AvModule, str, list[AvTransaction]]:
    wb = load_workbook(path, read_only=True)
    sheet_names = list(wb.sheetnames)
    wb.close()
    module = detect_module(path, sheet_names, av_settings)
    sheet = sheet_names[0]
    headers, raw_rows = _read_sheet_rows(path, sheet)
    validate_headers(module, headers, source_file=path.name, sheet=sheet)
    template_id, template_sheet = module_template(module)
    txns: list[AvTransaction] = []
    seen_in_file: set[str] = set()
    for row_no, row in enumerate(raw_rows, start=2):
        validate_row_cells(module, row, source_file=path.name, sheet=sheet, row_no=row_no)
        txn = row_to_av_transaction(row, module=module, source_file=path.name)
        if txn is None:
            msg = (
                f"{path.name} sheet {sheet!r} row {row_no}: "
                f"could not parse transaction date; "
                f"expected template {template_id} sheet {template_sheet!r}"
            )
            raise ValueError(msg)
        if txn.row_hash in seen_in_file:
            msg = (
                f"{path.name} sheet {sheet!r} row {row_no}: duplicate data row "
                f"(hash {txn.row_hash[:12]}); duplicate rows are not dropped silently. "
                f"Expected template {template_id} sheet {template_sheet!r}"
            )
            raise ValueError(msg)
        seen_in_file.add(txn.row_hash)
        txns.append(txn)
    if not txns:
        msg = f"{path.name}: no data rows after header on sheet {sheet!r}"
        raise ValueError(msg)
    return module, sheet, txns


def _last_posted(transactions: list[AvTransaction]) -> dict[str, date]:
    from datetime import date as Date

    out: dict[str, Date] = {}
    for txn in transactions:
        suffix = account_suffix_from_txn(txn)
        if not suffix:
            continue
        key = f"{suffix}:{txn.module.value}"
        prev = out.get(key)
        if prev is None or txn.txn_date > prev:
            out[key] = txn.txn_date
    return out


def import_snapshot_from_dir(
    client_id: str,
    source_dir: Path,
    dest_dir: Path,
    *,
    snapshot_date: str | None = None,
    av_settings: AvSnapshotSettings | None = None,
) -> AvSnapshot:
    if not source_dir.is_dir():
        msg = f"import directory not found: {source_dir}"
        raise FileNotFoundError(msg)

    dest_dir.mkdir(parents=True, exist_ok=True)
    xlsx_files = sorted(source_dir.glob("*.xlsx"))
    if not xlsx_files:
        msg = f"no .xlsx files in {source_dir}"
        raise FileNotFoundError(msg)

    all_txns: list[AvTransaction] = []
    files_meta: list[AvSnapshotFile] = []
    seen_hashes: set[str] = set()
    entity_names: set[str] = set()
    duplicates_skipped = 0

    for src in xlsx_files:
        dest = dest_dir / src.name
        shutil.copy2(src, dest)
        module, sheet, txns = import_workbook(dest, av_settings=av_settings)
        unique: list[AvTransaction] = []
        for txn in txns:
            if txn.row_hash in seen_hashes:
                duplicates_skipped += 1
                continue
            seen_hashes.add(txn.row_hash)
            unique.append(txn)
            if txn.entity:
                entity_names.add(txn.entity.strip())
        all_txns.extend(unique)
        files_meta.append(
            AvSnapshotFile(
                filename=dest.name,
                sha256=sha256_file(dest),
                module=module,
                sheet=sheet,
                row_count=len(unique),
            )
        )

    entities = sorted(entity_names)
    if not entities:
        msg = f"no entity names parsed from AV export rows in {source_dir}"
        raise ValueError(msg)
    primary_entity = entities[0] if len(entities) == 1 else " | ".join(entities[:3])

    snap_day = snapshot_date or dest_dir.name
    last_posted = _last_posted(all_txns)
    return AvSnapshot(
        client_id=client_id,
        entity=primary_entity,
        entities=entities,
        captured_at=datetime.now(UTC),
        snapshot_date=snap_day,
        last_posted_date=last_posted,
        files=files_meta,
        transactions=all_txns,
        duplicate_rows_skipped=duplicates_skipped,
    )