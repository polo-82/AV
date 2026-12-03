"""DE export ISINs absent from the AV snapshot (review input for AV lookup)."""

from __future__ import annotations

from dataclasses import dataclass

from statement_pipeline.av_snapshot.models import AvSnapshot
from statement_pipeline.av_snapshot.storage import load_snapshot
from statement_pipeline.clients.models import ClientConfig
from statement_pipeline.models import Statement
from statement_pipeline.reference.av_export_symbols import (
    build_snapshot_symbol_index,
    resolve_av_equity_export_symbol,
)
from statement_pipeline.reference.av_secmaster import _clean
from statement_pipeline.reference.secmaster_client import load_client_secmaster


@dataclass(frozen=True)
class DeIsinSnapshotGap:
    isin: str
    statement_name: str
    months: tuple[str, ...]
    resolver: str  # av_snapshot | secmaster | unresolved_symbol


def _snapshot_de_isins(snapshot: AvSnapshot | None) -> set[str]:
    if snapshot is None:
        return set()
    out: set[str] = set()
    for txn in snapshot.transactions:
        if txn.module.value != "de":
            continue
        if txn.isin:
            out.add(_clean(txn.isin))
    return out


def collect_de_isins_not_in_av_snapshot(
    statements: list[Statement],
    *,
    client: ClientConfig,
) -> list[DeIsinSnapshotGap]:
    snapshot = load_snapshot(client.client_id, client.repo_root())
    snapshot_isins = _snapshot_de_isins(snapshot)
    secmaster = load_client_secmaster(client)
    snapshot_symbols = build_snapshot_symbol_index(snapshot)

    by_isin: dict[str, dict[str, object]] = {}

    for st in statements:
        month = st.period_end.strftime("%b-%Y")
        for txn in st.pages.txns:
            if txn.route != "av_direct_equity_txn":
                continue
            ref = txn.security_ref
            if ref is None or not ref.isin:
                continue
            isin = _clean(ref.isin)
            if isin in snapshot_isins:
                continue
            row = by_isin.get(isin)
            if row is None:
                row = {
                    "name": ref.name or txn.description[:120],
                    "months": set(),
                    "unresolved": False,
                    "resolver": "",
                }
                by_isin[isin] = row
            months = row["months"]
            assert isinstance(months, set)
            months.add(month)
            resolved = resolve_av_equity_export_symbol(
                isin=isin,
                cusip=str(ref.cusip or ""),
                description=txn.description,
                secmaster=secmaster,
                snapshot_symbols=snapshot_symbols,
                statement_block=txn.description,
            )
            if resolved.unresolved:
                row["unresolved"] = True
            if not row["resolver"]:
                row["resolver"] = resolved.source
            elif resolved.source == "av_snapshot":
                row["resolver"] = "av_snapshot"

    out: list[DeIsinSnapshotGap] = []
    for isin, row in sorted(by_isin.items()):
        if row["unresolved"]:
            resolver = "unresolved_symbol"
        else:
            src = str(row["resolver"] or "secmaster")
            resolver = "secmaster" if src in {"secmaster", "av_snapshot"} else src
        months = row["months"]
        assert isinstance(months, set)
        out.append(
            DeIsinSnapshotGap(
                isin=isin,
                statement_name=str(row["name"]),
                months=tuple(sorted(months, key=lambda m: _month_key(m))),
                resolver=resolver,
            )
        )
    return out


def _month_key(label: str) -> tuple[int, int]:
    parts = label.split("-")
    if len(parts) != 2:
        return (0, 0)
    mon, year = parts[0], parts[1]
    order = {
        "Jan": 1,
        "Feb": 2,
        "Mar": 3,
        "Apr": 4,
        "May": 5,
        "Jun": 6,
        "Jul": 7,
        "Aug": 8,
        "Sep": 9,
        "Oct": 10,
        "Nov": 11,
        "Dec": 12,
    }
    return (int(year), order.get(mon, 0))


def summarize_de_isin_snapshot_gaps(gaps: list[DeIsinSnapshotGap]) -> dict[str, int]:
    secm = sum(1 for g in gaps if g.resolver == "secmaster")
    unresolved = sum(1 for g in gaps if g.resolver == "unresolved_symbol")
    return {"total": len(gaps), "secmaster": secm, "unresolved_symbol": unresolved}