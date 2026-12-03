"""Live AV lookup results layered on top of the bundled SecMaster snapshot."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime
from pathlib import Path

from statement_pipeline.reference.av_secmaster import AvRecord, _clean

LOOKUP_OVERLAY_FILENAME = "lookup_overlay.csv"
LOOKUP_OVERLAY_META = "LOOKUP_OVERLAY.txt"

OVERLAY_CSV_COLUMNS = (
    "asset_class",
    "cusip",
    "isin",
    "symbol",
    "statement_description",
    "av_name",
    "av_symbol",
    "av_isin",
    "av_cusip",
    "exchange_category",
    "found",
    "looked_up_on",
)


@dataclass(frozen=True)
class LookupOverlayRow:
    asset_class: str
    cusip: str
    isin: str
    symbol: str
    statement_description: str
    av_name: str
    av_symbol: str
    av_isin: str
    av_cusip: str
    exchange_category: str
    found: bool
    looked_up_on: Date | None


@dataclass(frozen=True)
class LookupOverlay:
    source_path: Path
    recorded_on: Date
    rows: tuple[LookupOverlayRow, ...]


def _parse_bool(value: object) -> bool:
    text = str(value or "").strip().lower()
    return text in {"1", "true", "yes", "y"}


def _parse_date(value: object) -> Date | None:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _asset_kind(asset_class: str, exchange_category: str) -> str:
    ac = asset_class.strip().lower()
    if ac in {"equity", "equities"}:
        return "Equities"
    if ac in {"mutual_fund", "mutualfund", "money_market_fund"}:
        return "MutualFunds"
    if ac in {"fixed_income", "bond", "bonds"}:
        return "Bonds"
    cat = exchange_category.upper()
    if "BOND" in cat or "FIXED" in cat:
        return "Bonds"
    if "FUND" in cat or "MUTUAL" in cat:
        return "MutualFunds"
    return "Equities"


def load_lookup_overlay(path: Path) -> LookupOverlay:
    if not path.is_file():
        msg = f"lookup overlay CSV not found: {path}"
        raise FileNotFoundError(msg)
    rows: list[LookupOverlayRow] = []
    max_lookup: Date | None = None
    with path.open(newline="", encoding="utf-8-sig", errors="replace") as fh:
        reader = csv.DictReader(fh)
        for raw in reader:
            looked_up = _parse_date(raw.get("looked_up_on"))
            if looked_up and (max_lookup is None or looked_up > max_lookup):
                max_lookup = looked_up
            rows.append(
                LookupOverlayRow(
                    asset_class=str(raw.get("asset_class") or "").strip(),
                    cusip=_clean(raw.get("cusip")),
                    isin=_clean(raw.get("isin")),
                    symbol=_clean(raw.get("symbol")),
                    statement_description=str(raw.get("statement_description") or "").strip(),
                    av_name=str(raw.get("av_name") or "").strip(),
                    av_symbol=_clean(raw.get("av_symbol")),
                    av_isin=_clean(raw.get("av_isin")),
                    av_cusip=_clean(raw.get("av_cusip")),
                    exchange_category=str(raw.get("exchange_category") or "").strip(),
                    found=_parse_bool(raw.get("found")),
                    looked_up_on=looked_up,
                )
            )
    recorded = max_lookup or Date.today()
    return LookupOverlay(source_path=path, recorded_on=recorded, rows=tuple(rows))


def write_lookup_overlay_meta(base_dir: Path, *, source: Path, recorded_on: Date) -> Path:
    meta = base_dir / LOOKUP_OVERLAY_META
    meta.write_text(
        "\n".join(
            [
                f"As of: {recorded_on.isoformat()}",
                f"Source: {source}",
                f"File: {LOOKUP_OVERLAY_FILENAME}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return meta


def import_lookup_overlay_csv(
    source_csv: Path,
    *,
    client_secmaster_dir: Path,
    merge: bool = True,
) -> LookupOverlay:
    incoming = load_lookup_overlay(source_csv)
    dest = client_secmaster_dir / LOOKUP_OVERLAY_FILENAME
    client_secmaster_dir.mkdir(parents=True, exist_ok=True)

    if merge and dest.is_file():
        existing = load_lookup_overlay(dest)
        merged = {_overlay_key(r): r for r in existing.rows}
        for row in incoming.rows:
            merged[_overlay_key(row)] = row
        rows = list(merged.values())
        recorded_on = max(
            (r.looked_up_on for r in rows if r.looked_up_on),
            default=incoming.recorded_on,
        )
        _write_overlay_csv(dest, rows)
        overlay = LookupOverlay(source_path=dest, recorded_on=recorded_on, rows=tuple(rows))
    else:
        dest.write_bytes(source_csv.read_bytes())
        overlay = load_lookup_overlay(dest)

    write_lookup_overlay_meta(client_secmaster_dir, source=dest, recorded_on=overlay.recorded_on)
    return overlay


def resolve_default_overlay_path(secmaster_dir: Path) -> Path | None:
    path = secmaster_dir / LOOKUP_OVERLAY_FILENAME
    return path if path.is_file() else None


def _overlay_key(row: LookupOverlayRow) -> str:
    if row.isin:
        return f"isin:{row.isin}"
    if row.av_isin:
        return f"isin:{row.av_isin}"
    if row.cusip:
        return f"cusip:{row.cusip}"
    if row.av_cusip:
        return f"cusip:{row.av_cusip}"
    if row.symbol:
        return f"sym:{row.symbol}"
    if row.av_symbol:
        return f"sym:{row.av_symbol}"
    text = row.statement_description[:120].upper()
    return f"desc:{text}"


def overlay_index(rows: tuple[LookupOverlayRow, ...]) -> dict[str, LookupOverlayRow]:
    return {_overlay_key(r): r for r in rows}


def overlay_records(rows: tuple[LookupOverlayRow, ...]) -> list[AvRecord]:
    """Convert found=yes overlay rows into synthetic AvRecord entries for matching."""
    out: list[AvRecord] = []
    for i, row in enumerate(rows, start=1):
        if not row.found:
            continue
        kind = _asset_kind(row.asset_class, row.exchange_category)
        cu = row.av_cusip or row.cusip
        isin = row.av_isin or row.isin
        tick = row.av_symbol or row.symbol
        name = row.av_name or row.statement_description
        out.append(
            AvRecord(
                kind=kind,
                file=LOOKUP_OVERLAY_FILENAME,
                row=i,
                cusip=_clean(cu),
                isin=_clean(isin),
                tick=_clean(tick),
                name=name,
                name2="",
                cusip_raw=cu,
                isin_raw=isin,
                tick_raw=tick,
            )
        )
    return out


def _write_overlay_csv(path: Path, rows: list[LookupOverlayRow]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(OVERLAY_CSV_COLUMNS))
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "asset_class": row.asset_class,
                    "cusip": row.cusip,
                    "isin": row.isin,
                    "symbol": row.symbol,
                    "statement_description": row.statement_description,
                    "av_name": row.av_name,
                    "av_symbol": row.av_symbol,
                    "av_isin": row.av_isin,
                    "av_cusip": row.av_cusip,
                    "exchange_category": row.exchange_category,
                    "found": "yes" if row.found else "no",
                    "looked_up_on": row.looked_up_on.isoformat() if row.looked_up_on else "",
                }
            )