"""Asset Vantage security master loader and custodian matching."""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

AV_FILES = (
    ("Bonds", "AV_SecMaster_Bonds_"),
    ("Equities", "AV_SecMaster_Equities_"),
    ("MutualFunds", "AV_SecMaster_MutualFunds_"),
)

AV_EXEMPT = {
    "FX Option": "Derivative (FX option)",
    "Equity Option": "Derivative (listed equity option)",
    "Time Deposit": "Cash (time deposit)",
}

STOP = frozenset(
    "INC CORP CORPORATION CO COMPANY LTD LIMITED PLC SA NV AG THE OF AND CL CLASS "
    "COM COMMON STK STOCK SHS SHARES ADR SPON SPONSORED FUND TRUST LP LLC GROUP "
    "HLDGS HOLDINGS HLDG INTL INTERNATIONAL NEW ORD ORDINARY A B C F SER SERIES".split()
)

CATEGORY_ORDER: dict[str, list[str]] = {
    "Municipal Bond": ["Bonds", "Equities", "MutualFunds"],
    "Money Market Fund": ["MutualFunds", "Equities", "Bonds"],
    "Closed-End Fund": ["Equities", "MutualFunds", "Bonds"],
}


@dataclass(frozen=True)
class AvRecord:
    kind: str
    file: str
    row: int
    cusip: str
    isin: str
    tick: str
    name: str
    name2: str
    cusip_raw: str
    isin_raw: str
    tick_raw: str


@dataclass(frozen=True)
class SecuritySummary:
    security_id: str
    sedol: str
    isin: str
    ticker: str
    description: str
    category: str
    local_ccy: str
    status: str
    note: str
    av: AvRecord | None
    ncand: int


@dataclass(frozen=True)
class MatchResult:
    status: str
    method_note: str
    av: AvRecord | None


class AvSecurityMaster:
    def __init__(
        self,
        directory: Path,
        *,
        extra_records: list[AvRecord] | None = None,
    ) -> None:
        self.directory = directory
        self.records: list[AvRecord] = []
        self.idx_c: dict[str, list[tuple[AvRecord, bool]]] = defaultdict(list)
        self.idx_i: dict[str, list[AvRecord]] = defaultdict(list)
        self.idx_t: dict[str, list[AvRecord]] = defaultdict(list)
        self._load()
        if extra_records:
            self._index_records(extra_records)

    def _index_records(self, records: list[AvRecord]) -> None:
        for rec in records:
            self.records.append(rec)
            for key, padded in _cusip_keys(rec.cusip_raw or rec.cusip):
                self.idx_c[key].append((rec, padded))
            if len(rec.isin) == 12:
                self.idx_i[rec.isin].append(rec)
            if rec.tick:
                self.idx_t[rec.tick].append(rec)

    def _load(self) -> None:
        csv.field_size_limit(10**9)
        for kind, prefix in AV_FILES:
            matches = sorted(p.name for p in self.directory.iterdir() if p.name.startswith(prefix))
            if not matches:
                msg = f"no AV file with prefix {prefix} in {self.directory}"
                raise FileNotFoundError(msg)
            fn = matches[0]
            path = self.directory / fn
            with path.open(newline="", encoding="utf-8-sig", errors="replace") as fh:
                reader = csv.DictReader(fh)
                for line_no, row in enumerate(reader, start=2):
                    if kind == "Bonds":
                        cu = row["CUSIP"]
                        isin = row["ISIN"]
                        tk = row["Symbol"]
                        nm = row["Scrip Name"]
                        nm2 = row["Issuer Name"]
                    elif kind == "Equities":
                        cu = row["cusip"]
                        isin = row["isin"]
                        tk = row["symbol"]
                        nm = row["companyname"]
                        nm2 = ""
                    else:
                        cu = ""
                        isin = row["isin"]
                        tk = row["symbol"]
                        nm = row["sname"]
                        nm2 = ""
                    rec = AvRecord(
                        kind=kind,
                        file=fn,
                        row=line_no,
                        cusip=_clean(cu),
                        isin=_clean(isin),
                        tick=_clean(tk),
                        name=nm or "",
                        name2=nm2 or "",
                        cusip_raw=cu or "",
                        isin_raw=isin or "",
                        tick_raw=tk or "",
                    )
                    self.records.append(rec)
                    for key, padded in _cusip_keys(cu):
                        self.idx_c[key].append((rec, padded))
                    if len(rec.isin) == 12:
                        self.idx_i[rec.isin].append(rec)
                    if rec.tick:
                        self.idx_t[rec.tick].append(rec)

    def match_security(
        self,
        security_id: str,
        isin: str,
        ticker: str,
        description: str,
        category: str,
    ) -> MatchResult:
        sid = _clean(security_id)
        isin_c = _clean(isin)
        tick = _clean(ticker)
        notes: list[str] = []
        cands = self.idx_c.get(sid, [])
        ok: list[tuple[AvRecord, bool]] = []
        for rec, padded in cands:
            if padded and isin_c and rec.isin and rec.isin != isin_c:
                notes.append(
                    f"padded-CUSIP candidate rejected (ISIN {rec.isin_raw} != {isin_c})"
                )
                continue
            ok.append((rec, padded))
        if ok:
            chosen = _pick([x[0] for x in ok], description, category)
            padded = next(p for r, p in ok if r is chosen)
            extra: list[str] = []
            if padded:
                extra.append("AV CUSIP had leading zeros restored")
            if isin_c and chosen.isin and chosen.isin != isin_c:
                extra.append(f"ISIN conflict: AV {chosen.isin_raw} vs custodian {isin_c}")
            if len(ok) > 1:
                extra.append(f"{len(ok)} AV candidates; best name chosen")
            return MatchResult(
                status="Matched by CUSIP",
                method_note="; ".join(notes + extra),
                av=chosen,
            )
        if isin_c and isin_c in self.idx_i:
            cs = self.idx_i[isin_c]
            chosen = _pick(cs, description, category)
            note = "; ".join(
                notes
                + ([f"{len(cs)} AV candidates; best name chosen"] if len(cs) > 1 else [])
            )
            return MatchResult(status="Matched by ISIN", method_note=note, av=chosen)
        if tick and tick in self.idx_t:
            cs = self.idx_t[tick]
            chosen = _pick(cs, description, category)
            note = "; ".join(
                notes
                + ["ticker-only match, no CUSIP/ISIN agreement"]
                + ([f"{len(cs)} AV candidates"] if len(cs) > 1 else [])
            )
            return MatchResult(status="Weak ticker-only", method_note=note, av=chosen)
        return MatchResult(status="Not in AV", method_note="; ".join(notes), av=None)

    def classify_security(
        self,
        security_id: str,
        sedol: str,
        isin: str,
        ticker: str,
        description: str,
        category: str,
    ) -> SecuritySummary:
        if category in AV_EXEMPT:
            return SecuritySummary(
                security_id=security_id,
                sedol=sedol,
                isin=isin,
                ticker=ticker,
                description=description,
                category=category,
                local_ccy="",
                status="Excluded cash-derivative",
                note=AV_EXEMPT[category],
                av=None,
                ncand=0,
            )
        result = self.match_security(security_id, isin, ticker, description, category)
        return SecuritySummary(
            security_id=security_id,
            sedol=sedol,
            isin=isin,
            ticker=ticker,
            description=description,
            category=category,
            local_ccy="",
            status=result.status,
            note=result.method_note,
            av=result.av,
            ncand=0,
        )


def _clean(value: object) -> str:
    text = re.sub(r"\s+", "", str(value or "")).upper()
    return "" if text == "NULL" else text


def _cusip_keys(value: object) -> list[tuple[str, bool]]:
    text = _clean(value)
    if len(text) == 9:
        return [(text, False)]
    if len(text) in (7, 8) and text.isalnum():
        return [("0" * (9 - len(text)) + text, True)]
    return []


def _toks(text: str) -> list[str]:
    return [t for t in re.findall(r"[A-Z0-9]+", text.upper()) if t not in STOP and len(t) > 1]


def _sim(cust: str, av: str) -> float:
    return SequenceMatcher(None, " ".join(_toks(cust)), " ".join(_toks(av))).ratio()


def _pick(cands: list[AvRecord], description: str, category: str) -> AvRecord:
    order = CATEGORY_ORDER.get(category, ["Equities", "Bonds", "MutualFunds"])
    return max(
        cands,
        key=lambda r: (
            round(_sim(description, r.name + " " + r.name2), 3),
            -order.index(r.kind),
            -r.row,
        ),
    )


def read_av_secmaster_as_of(base: Path) -> Date | None:
    current = base / "CURRENT.txt"
    if current.is_file():
        for line in current.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("As of:"):
                text = stripped.split(":", 1)[1].strip()
                return datetime.strptime(text, "%Y-%m-%d").date()
    for csv_path in sorted(base.glob("AV_SecMaster_*.csv")):
        m = re.search(r"(\d{8})", csv_path.name)
        if m:
            return datetime.strptime(m.group(1), "%Y%m%d").date()
    return None


def resolve_av_directory(base: Path) -> Path:
    current = base / "CURRENT.txt"
    if current.is_file():
        for line in current.read_text(encoding="utf-8").splitlines():
            if line.startswith("Folder:"):
                folder = line.split(":", 1)[1].strip()
                candidate = Path(folder)
                if candidate.is_dir():
                    return candidate
    if base.is_dir() and any(base.glob("AV_SecMaster_*.csv")):
        return base
    msg = f"could not resolve AV security master directory from {base}"
    raise FileNotFoundError(msg)