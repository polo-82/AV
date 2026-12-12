"""Persist and load AV snapshots under client reference_inputs."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from statement_pipeline.av_snapshot.models import AvSnapshot


def snapshot_root(client_id: str, repo_root: Path) -> Path:
    return repo_root / "clients" / client_id / "reference" / "av_snapshot"


def list_snapshot_dates(client_id: str, repo_root: Path) -> list[str]:
    root = snapshot_root(client_id, repo_root)
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir())


def snapshot_json_path(client_id: str, repo_root: Path, snapshot_date: str) -> Path:
    return snapshot_root(client_id, repo_root) / snapshot_date / "snapshot.json"


def save_snapshot(snapshot: AvSnapshot, repo_root: Path) -> Path:
    dest = snapshot_json_path(snapshot.client_id, repo_root, snapshot.snapshot_date)
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = snapshot.model_dump(mode="json")
    dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    latest = snapshot_root(snapshot.client_id, repo_root) / "CURRENT.txt"
    latest.write_text(snapshot.snapshot_date + "\n", encoding="utf-8")
    return dest


def load_snapshot(
    client_id: str,
    repo_root: Path,
    snapshot_date: str | None = None,
) -> AvSnapshot | None:
    root = snapshot_root(client_id, repo_root)
    if snapshot_date is None:
        current = root / "CURRENT.txt"
        if not current.is_file():
            dates = list_snapshot_dates(client_id, repo_root)
            if not dates:
                return None
            snapshot_date = dates[-1]
        else:
            snapshot_date = current.read_text(encoding="utf-8").strip()
    path = snapshot_json_path(client_id, repo_root, snapshot_date)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return AvSnapshot.model_validate(data)


def last_posted_for_export(
    snapshot: AvSnapshot | None,
    account_suffix: str,
    export: str,
) -> date | None:
    if snapshot is None:
        return None
    key = f"{account_suffix}:{export}"
    return snapshot.last_posted_date.get(key)


def snapshot_status_lines(snapshot: AvSnapshot) -> list[str]:
    ents = snapshot.entities or ([snapshot.entity] if snapshot.entity else [])
    lines = [
        f"client={snapshot.client_id} entities={len(ents)} "
        f"captured={snapshot.captured_at.isoformat()} date={snapshot.snapshot_date}",
        f"entity_primary={snapshot.entity!r}",
        f"transactions={len(snapshot.transactions)} files={len(snapshot.files)}",
    ]
    if snapshot.duplicate_rows_skipped:
        lines.append(
            f"duplicate_rows_skipped={snapshot.duplicate_rows_skipped} "
            "(identical rows collapsed across files; not plugged into totals)"
        )
    if len(ents) > 1:
        lines.append(f"  entity_names: {', '.join(ents)}")
    counts: dict[str, int] = {}
    entity_counts: dict[str, int] = {}
    date_min: dict[str, date | None] = {}
    date_max: dict[str, date | None] = {}
    for txn in snapshot.transactions:
        mod = txn.module.value
        counts[mod] = counts.get(mod, 0) + 1
        if txn.entity:
            entity_counts[txn.entity] = entity_counts.get(txn.entity, 0) + 1
        prior_min = date_min.get(mod)
        date_min[mod] = txn.txn_date if prior_min is None else min(prior_min, txn.txn_date)
        prior_max = date_max.get(mod)
        date_max[mod] = txn.txn_date if prior_max is None else max(prior_max, txn.txn_date)
    for mod in sorted(counts):
        lines.append(
            f"  module {mod}: rows={counts[mod]} "
            f"range={date_min[mod]}..{date_max[mod]}"
        )
    for ent, n in sorted(entity_counts.items()):
        lines.append(f"  entity {ent!r}: rows={n}")
    for key, dt in sorted(snapshot.last_posted_date.items()):
        lines.append(f"  last_posted {key}: {dt}")
    return lines