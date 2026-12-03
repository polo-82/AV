"""JPM custodian headerless 59-field tax-lot export → canonical Statement."""

from __future__ import annotations

import csv
import hashlib
import re
from collections import OrderedDict
from datetime import date as Date
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from statement_pipeline.models import (
    ReportedTotals,
    SecurityRef,
    SourceRef,
    Statement,
    StatementPages,
    StatementType,
    TaxLot,
)
from statement_pipeline.reference.av_secmaster import AvSecurityMaster, SecuritySummary
from statement_pipeline.tax_lot_detail import TaxLotDetail


def _num(value: str) -> Decimal:
    stripped = value.strip()
    if not stripped:
        return Decimal("0")
    return Decimal(stripped)


def _dte(value: str) -> Date | None:
    stripped = value.strip()
    if not stripped or set(stripped) == {"0"}:
        return None
    return datetime.strptime(stripped, "%Y%m%d").date()


def _category(fields: list[str]) -> str:
    sub = fields[16].strip()
    cls = fields[15].strip()
    sid = fields[5].strip()
    text = " ".join(x.strip() for x in fields[10:15])
    qty = _num(fields[30])
    if sid.startswith("XEUR"):
        return "FX Option"
    if sub == "TIME DEPOSIT":
        return "Time Deposit"
    if sub == "MISC SHORT TERM":
        return "Money Market Fund"
    if cls == "EQ & COMMON STK" and qty < 0 and re.search(r"\b(PUT|CALL)\s+\d\d/\d\d/\d\d", text):
        return "Equity Option"
    if sub in ("GEN OBLIG MUNI", "REVENUE MUNI", "BOND MAT IN 1 YR"):
        return "Municipal Bond"
    if sub == "PREFERRED STOCK":
        return "Preferred Stock"
    if sub == "LG CAP EQ FUND":
        return "ETF"
    if sub == "TAXABLE BOND FND":
        return "Closed-End Fund"
    if sub == "OTHER FUNDS":
        return "Private Fund / LP Interest"
    if sub == "UNCLASSIFD/OTHER" and "RT" in text.split():
        return "Rights"
    if cls == "EQ & COMMON STK":
        return "Equity"
    return "Other"


def extract_jpm_taxlot_statement(
    custodian_path: Path,
    *,
    av_directory: Path,
    statement_id: str | None = None,
) -> Statement:
    source_bytes = custodian_path.read_bytes()
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    source_name = custodian_path.name

    rows = list(csv.reader(source_bytes.decode("latin-1").splitlines()))
    if not rows:
        msg = "custodian export is empty"
        raise ValueError(msg)
    if not all(len(r) == 59 for r in rows):
        msg = "custodian export must have 59 fields per row"
        raise ValueError(msg)

    as_of = _dte(rows[0][4])
    if as_of is None or not all(_dte(r[4]) == as_of for r in rows):
        msg = "inconsistent or missing as-of dates"
        raise ValueError(msg)

    av = AvSecurityMaster(av_directory)
    details: list[TaxLotDetail] = []
    security_index: OrderedDict[str, SecuritySummary] = OrderedDict()

    for line_no, raw in enumerate(rows, start=1):
        t = [x.strip() for x in raw]
        sid = t[5]
        description = " ".join(x for x in t[10:15] if x)
        category = _category(raw)
        if sid not in security_index:
            security_index[sid] = av.classify_security(
                sid,
                t[6],
                t[7],
                t[8],
                description,
                category,
            )
        sec = security_index[sid]
        mvb = _num(t[33])
        mvl = _num(t[34])
        cb = _num(t[31])
        cl = _num(t[32])
        glb = _num(t[35]) + _num(t[37])
        gll = _num(t[36]) + _num(t[38])
        detail = TaxLotDetail(
            source_file=source_name,
            source_row=line_no,
            account=t[0],
            sub_acct=t[2],
            account_name=t[3],
            as_of_date=as_of,
            security_id=sid,
            sedol=t[6],
            isin=t[7],
            ticker=t[8],
            description=description,
            category=category,
            asset_class=t[15],
            sub_class=t[16],
            industry_code=t[17],
            base_ccy=t[18],
            local_ccy=t[19],
            price_date=_dte(t[23]),
            price_base=_num(t[24]),
            price_local=_num(t[25]),
            fx_rate=_num(t[26]),
            location=t[27],
            trade_date=_dte(t[28]),
            settle_date=_dte(t[29]),
            quantity=_num(t[30]),
            cost_base=cb,
            cost_local=cl,
            market_value_base=mvb,
            market_value_local=mvl,
            st_unreal_gl_base=_num(t[35]),
            st_unreal_gl_local=_num(t[36]),
            lt_unreal_gl_base=_num(t[37]),
            lt_unreal_gl_local=_num(t[38]),
            unreal_gl_total_base=mvb - cb,
            unreal_gl_total_local=mvl - cl,
            gl_diff_base=(mvb - cb) - glb,
            gl_diff_local=(mvl - cl) - gll,
            unit_cost_base=_num(t[39]),
            unit_cost_local=_num(t[40]),
            alt_cost_f53_base=_num(t[52]),
            alt_cost_f54_local=_num(t[53]),
            amt_f43=_num(t[42]),
            amt_f44=_num(t[43]),
            f42_date=_dte(t[41]),
            f45_flag=t[44],
            f47_code=t[46],
            f48_qty_like=_num(t[47]),
            f49_uc=t[48],
            f55_flag=t[54],
            f57_related_id=t[56],
            av_status=sec.status,
            av_match_method=sec.note,
            av_file=sec.av.file if sec.av else None,
            av_row=sec.av.row if sec.av else None,
            av_name=sec.av.name if sec.av else None,
        )
        details.append(detail)

    tax_lots = [
        TaxLot(
            security_ref=SecurityRef(
                name=d.description,
                cusip=d.security_id if len(d.security_id) <= 9 else None,
                isin=d.isin or None,
                ticker=d.ticker or None,
            ),
            acquired_date=d.trade_date or d.as_of_date,
            quantity=d.quantity,
            cost_basis=d.cost_base,
            source_ref=SourceRef(page=1, snippet=f"custodian row {d.source_row}"),
        )
        for d in details
    ]

    accounts = sorted({d.account for d in details})
    account_ref = accounts[0] if len(accounts) == 1 else "MULTI"
    sid = statement_id or f"jpm-taxlots-{as_of.isoformat()}"

    return Statement(
        id=sid,
        source_file=str(custodian_path),
        source_sha256=source_sha,
        institution="JPMorgan",
        account_ref=account_ref,
        statement_type=StatementType.TAX_LOT,
        period_start=as_of,
        period_end=as_of,
        currency="USD",
        reported_totals=ReportedTotals(
            row_counts={"tax_lots": len(tax_lots), "tax_lot_details": len(details)}
        ),
        pages=StatementPages(tax_lots=tax_lots, tax_lot_details=details),
    )