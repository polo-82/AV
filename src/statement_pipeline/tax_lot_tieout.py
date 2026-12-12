"""Tax-lot source tie-out checks (never plug residuals)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from statement_pipeline.extractors.tax_lot_excel.readers.pershing_netx_ugl import load_pershing_summary_rows
from statement_pipeline.models import Statement

_TOL = Decimal("0.01")


@dataclass(frozen=True)
class TaxLotTieOutLine:
    metric: str
    actual: str
    expected: str
    residual: Decimal


@dataclass(frozen=True)
class TaxLotTieOutReport:
    lines: tuple[TaxLotTieOutLine, ...]
    worst_residual: Decimal
    lots_market_value_sum: Decimal
    source_reported_total_mv: Decimal | None


def _short_term(term: str) -> bool:
    t = term.strip().upper()
    return not t or t == "SHORT"


def _worst(lines: list[TaxLotTieOutLine]) -> Decimal:
    if not lines:
        return Decimal("0")
    return max((abs(line.residual) for line in lines), default=Decimal("0"))


def build_tax_lot_tieout(statement: Statement) -> TaxLotTieOutReport:
    lots = statement.pages.tax_lot_details
    fmt = statement.reported_totals.excel_format or ""
    lines: list[TaxLotTieOutLine] = []
    lot_mv_sum = sum((lot.market_value_base for lot in lots), start=Decimal("0"))

    if fmt == "holdings_grid":
        lot_price_res = Decimal("0")
        lot_gl_res = Decimal("0")
        lot_unit_cost_res = Decimal("0")
        for lot in lots:
            if lot.quantity and lot.price_base:
                implied = (lot.quantity * lot.price_base).quantize(Decimal("0.01"))
                lot_price_res = max(lot_price_res, abs(implied - lot.market_value_base))
            gl_implied = (lot.market_value_base - lot.cost_base).quantize(Decimal("0.01"))
            lot_gl_res = max(lot_gl_res, abs(gl_implied - lot.unreal_gl_total_base))
            if lot.quantity and lot.unit_cost_base:
                implied_cost = (lot.quantity * lot.unit_cost_base).quantize(Decimal("0.01"))
                tol = (lot.quantity * Decimal("0.005")).quantize(Decimal("0.01"))
                gap = abs(implied_cost - lot.cost_base)
                if gap > tol:
                    excess = gap - tol
                    lot_unit_cost_res = max(lot_unit_cost_res, excess)
        lines.append(
            TaxLotTieOutLine(
                "Per-lot max |Qty×Price − MV|",
                str(lot_price_res),
                f"≤ {_TOL}",
                lot_price_res,
            )
        )
        lines.append(
            TaxLotTieOutLine(
                "Per-lot max |MV−Cost − Unrealized G/L|",
                str(lot_gl_res),
                f"≤ {_TOL}",
                lot_gl_res,
            )
        )
        lines.append(
            TaxLotTieOutLine(
                "Per-lot max |Qty×UnitCost − Cost| above qty×0.005",
                str(lot_unit_cost_res.quantize(Decimal("0.01"))),
                f"≤ {_TOL}",
                lot_unit_cost_res,
            )
        )
        by_acct: dict[str, Decimal] = defaultdict(Decimal)
        by_sec: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for lot in lots:
            by_acct[lot.account] += lot.market_value_base
            by_sec[(lot.account, lot.ticker or lot.security_id)] += lot.market_value_base
        for acct, total in sorted(by_acct.items()):
            lines.append(
                TaxLotTieOutLine(
                    f"Account {acct} sum MV",
                    str(total.quantize(Decimal("0.01"))),
                    "(informational)",
                    Decimal("0"),
                )
            )
        for (acct, sym), total in sorted(by_sec.items())[:5]:
            lines.append(
                TaxLotTieOutLine(
                    f"Security {sym} @ {acct} sum MV (sample)",
                    str(total.quantize(Decimal("0.01"))),
                    "(informational)",
                    Decimal("0"),
                )
            )
        if len(by_sec) > 5:
            lines.append(
                TaxLotTieOutLine(
                    "Additional per-security MV subtotals",
                    str(len(by_sec)),
                    "(informational)",
                    Decimal("0"),
                )
            )
        return TaxLotTieOutReport(
            lines=tuple(lines),
            worst_residual=_worst(lines),
            lots_market_value_sum=lot_mv_sum,
            source_reported_total_mv=None,
        )

    if fmt == "pershing_netx_ugl":
        totals = statement.reported_totals.txn_type_totals
        sum_gl = sum((lot.unreal_gl_total_base for lot in lots), start=Decimal("0"))
        banner_net = totals.get("banner_net_unrealized_gl")
        if banner_net is not None:
            res = (sum_gl - banner_net).quantize(Decimal("0.01"))
            lines.append(
                TaxLotTieOutLine(
                    "Sum lot Gain/Loss vs banner Net Unrealized",
                    str(sum_gl),
                    str(banner_net),
                    res,
                )
            )
        else:
            lines.append(
                TaxLotTieOutLine(
                    "Sum lot Gain/Loss vs banner Net Unrealized",
                    str(sum_gl),
                    "MISSING",
                    Decimal("0"),
                )
            )
        st_gain = sum(
            (lot.unreal_gl_total_base for lot in lots if lot.unreal_gl_total_base > 0 and _short_term(lot.f49_uc)),
            start=Decimal("0"),
        )
        st_loss = sum(
            (lot.unreal_gl_total_base for lot in lots if lot.unreal_gl_total_base < 0 and _short_term(lot.f49_uc)),
            start=Decimal("0"),
        )
        for label, actual, banner_key in (
            ("Short-term gain (lots)", st_gain, "banner_short_term_gain"),
            ("Short-term loss (lots)", st_loss, "banner_short_term_loss"),
        ):
            exp = totals.get(banner_key)
            if exp is not None:
                lines.append(
                    TaxLotTieOutLine(label, str(actual), str(exp), (actual - exp).quantize(Decimal("0.01")))
                )
        sec_count = statement.reported_totals.row_counts.get("excel_securities_with_lots")
        banner_rec = statement.reported_totals.row_counts.get("banner_number_of_records")
        if banner_rec:
            note = (
                "Banner 'Number of records' counts unique securities with lot rows "
                "(not raw lot count)."
            )
            lines.append(
                TaxLotTieOutLine(
                    "Securities with ≥1 lot row",
                    str(sec_count),
                    str(banner_rec),
                    Decimal(sec_count or 0) - Decimal(banner_rec),
                )
            )
            lines.append(
                TaxLotTieOutLine("Number of records meaning", note, "", Decimal("0"))
            )
        path = Path(statement.source_file)
        if path.is_file():
            summaries = load_pershing_summary_rows(path)
            by_sec: dict[str, list] = defaultdict(list)
            for lot in lots:
                key = lot.security_id or lot.ticker
                by_sec[key].append(lot)
            worst_pos = Decimal("0")
            for sec_id, summary in summaries.items():
                group = by_sec.get(sec_id, [])
                if not group:
                    continue
                q = sum((lot.quantity for lot in group), start=Decimal("0"))
                cost = sum((lot.cost_base for lot in group), start=Decimal("0"))
                mv = sum((lot.market_value_base for lot in group), start=Decimal("0"))
                gl = sum((lot.unreal_gl_total_base for lot in group), start=Decimal("0"))
                worst_pos = max(
                    worst_pos,
                    abs(q - summary["quantity"]),
                    abs(cost - summary["cost"]),
                    abs(mv - summary["mv"]),
                    abs(gl - summary["gl"]),
                )
            lines.append(
                TaxLotTieOutLine(
                    "Max |summary − lot sums| (Multiple rows)",
                    str(worst_pos.quantize(Decimal("0.01"))),
                    f"≤ {_TOL}",
                    worst_pos,
                )
            )
        return TaxLotTieOutReport(
            lines=tuple(lines),
            worst_residual=_worst(lines),
            lots_market_value_sum=lot_mv_sum,
            source_reported_total_mv=banner_net,
        )

    reported = statement.reported_totals.total_market_value
    if reported is None:
        lines.append(
            TaxLotTieOutLine(
                "Sum lot market values (base)",
                str(lot_mv_sum),
                "MISSING",
                Decimal("0"),
            )
        )
        return TaxLotTieOutReport(
            lines=tuple(lines),
            worst_residual=Decimal("0"),
            lots_market_value_sum=lot_mv_sum,
            source_reported_total_mv=None,
        )
    residual = lot_mv_sum - reported
    lines.append(
        TaxLotTieOutLine(
            "Sum lot market values (base)",
            str(lot_mv_sum),
            str(reported),
            residual,
        )
    )
    return TaxLotTieOutReport(
        lines=tuple(lines),
        worst_residual=abs(residual),
        lots_market_value_sum=lot_mv_sum,
        source_reported_total_mv=reported,
    )