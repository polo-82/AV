"""Deterministic Pershing brokerage statement extractor (activity + holdings)."""

from __future__ import annotations

import re
import uuid
from datetime import date as Date
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from statement_pipeline.av_snapshot.storage import load_snapshot
from statement_pipeline.clients.models import (
    ClientAccount,
    ClientConfig,
    FdicInterestDateRules,
    UnitizedSweepConfig,
)
from statement_pipeline.extractors.pdf_util import (
    ExtractedPage,
    extract_pages,
    sha256_file,
)
from statement_pipeline.models import (
    AVExportContext,
    ExtractionIssue,
    Holding,
    ReportedTotals,
    SecurityRef,
    SourceRef,
    Statement,
    StatementPages,
    StatementType,
    Txn,
    TxnType,
)
from statement_pipeline.reference.av_export_names import resolve_unitized_fund_export_name
from statement_pipeline.reference.av_export_symbols import (
    SnapshotSymbolIndex,
    build_snapshot_symbol_index,
    resolve_av_equity_export_symbol,
)
from statement_pipeline.reference.av_secmaster import (
    AvRecord,
    AvSecurityMaster,
    read_av_secmaster_as_of,
)
from statement_pipeline.reference.av_snapshot_fund_names import (
    SnapshotFundNameIndex,
    build_snapshot_fund_name_index,
)
from statement_pipeline.reference.lookup_overlay import LookupOverlayRow
from statement_pipeline.reference.secmaster_client import (
    client_overlay_index,
    load_client_secmaster,
)
from statement_pipeline.reference.security_identifiers import (
    IdentifierAvLookup,
    cusip_check_digit,
    isin_is_valid,
    pershing_identifier_av_lookup,
    pershing_identifier_stats,
    reset_pershing_identifier_stats,
    set_pershing_identifier_av_lookup,
    validate_cusip,
    validate_isin,
)
from statement_pipeline.routing.classifier import ActivityRouter
from statement_pipeline.routing.registration import attach_pending_export_metadata
from statement_pipeline.routing.sweep_mmf import mmf_detail_export_route

ACCOUNT_RE = re.compile(r"Account Number:\s*([A-Z0-9\-]+)")
PERIOD_RE = re.compile(
    r"([A-Za-z]+ \d{1,2}, \d{4})\s*-\s*([A-Za-z]+ \d{1,2}, \d{4})",
)
BEGIN_ACCOUNT_RE = re.compile(r"BEGINNING ACCOUNT VALUE\s+([\d,]+\.\d{2})")
END_ACCOUNT_RE = re.compile(r"ENDING ACCOUNT VALUE\s+\$?([\d,]+\.\d{2})")
HOLDING_ISIN_RE = re.compile(r"ISIN#([A-Z0-9]{12})")
HOLDING_CUSIP_RE = re.compile(r"CUSIP:\s*([A-Z0-9]+)")
HOLDING_TICKER_RE = re.compile(r"Security Identifier:\s*(\S+)")
ISIN_INLINE_RE = re.compile(r"ISIN#\s*([A-Z0-9]{12})", re.IGNORECASE)
TRADE_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{1,2})\s+(\d{1,2}/\d{1,2}/\d{1,2})\s+"
    r"(SOLD|PURCHASED)\s+(.+?)\s+"
    r"(-?\d[\d,]*\.\d+)\s+([\d,]+\.\d+)\s+(-?[\d,]+\.\d+)\s+"
    r"(USD|EUR|GBP|JPY|CHF|CAD|HKD|AUD|SGD|CNY|KRW|TWD|INR|NZD|MXN|BRL|ZAR|SEK|NOK|DKK|PLN|CZK|HUF|ILS)"
    r"(?:\s+(?:[A-Z]{1,5}\s+)?TRANSACTION|\s+[A-Z]{1,5})?\s*$",
)
TRADE_AVG_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{1,2})\s+(\d{1,2}/\d{1,2}/\d{1,2})\s+"
    r"(SOLD|PURCHASED)\s+(.+?)\s+AVERAGE UNIT(?:\s+PRICE)?(?:\s+TRANSACTION)?\s+"
    r"(-?[\d,]+\.\d+)\s+([\d,]+\.\d+)\s+(-?[\d,]+\.\d+)\s+"
    r"(USD|EUR|GBP|JPY|CHF|CAD|HKD|AUD|SGD|CNY|KRW|TWD|INR|NZD|MXN|BRL|ZAR|SEK|NOK|DKK|PLN|CZK|HUF|ILS)"
    r"(?:\s+(?:[A-Z]{1,5}\s+)?TRANSACTION|\s+[A-Z]{1,5})?\s*$",
)
_TRADE_TICKER_TAIL_RE = re.compile(
    r"(?P<head>.*?USD)\s+"
    r"(?:[A-Z]{1,5}\s+)*(?:DUE\s+BILLS\s+)?(?:AVERAGE\s+UNIT\s+)?PRICE(?:\s+TRANSACTION)?\s*$",
    re.IGNORECASE,
)
TRADE_BIC_HEAD_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{1,2})\s+(\d{1,2}/\d{1,2}/\d{1,2})\s+"
    r"(SOLD|PURCHASED)\s+(.+?)\s+BIC CODE\s+"
    r"(-?[\d,]+\.\d+)\s+([\d,]+\.\d+)\s+(-?[\d,]+\.\d+)\s+"
    r"(USD|EUR|GBP|JPY|CHF|CAD|HKD|AUD|SGD|CNY|KRW|TWD|INR|NZD|MXN|BRL|ZAR|SEK|NOK|DKK|PLN|CZK|HUF|ILS)\b",
)
FINAL_USD_IN_BLOCK_RE = re.compile(r"(-?[\d,]+\.\d+)\s+US(?:D)?\b", re.IGNORECASE)
FOREIGN_TRADE_USD_TAIL_RE = re.compile(
    r"(-?[\d,]+\.\d+)\s+US(?:D)?\s*$",
    re.IGNORECASE,
)
CASH_USD_RE = re.compile(
    r"^(\d{2}/\d{2}/\d{2})\s+(.+?)\s+(-?[\d,]+\.\d+)\s+USD\s*$",
)
BIC_USD_RE = re.compile(
    r"^(.+?)\s+BIC CODE\b.*?\s+(-?[\d,]+\.\d+)\s+USD\s*$",
    re.IGNORECASE,
)
DIVIDEND_RE = re.compile(
    r"^(\d{2}/\d{2}/\d{2})\s+"
    r"(CASH DIVIDEND RECEIVED|FOREIGN SECURITY DIVIDEND|FOREIGN SECURITY DIVIDEND)\s+"
    r"(.+?)\s+([\d,]+\.\d+)\s+(USD|EUR|GBP)\s*$",
    re.IGNORECASE,
)
DIVIDEND_SIMPLE_RE = re.compile(
    r"^(\d{2}/\d{2}/\d{2})\s+CASH DIVIDEND RECEIVED.*?([\d,]+\.\d+)\s+USD\b",
    re.IGNORECASE,
)
FOREIGN_DIVIDEND_RE = re.compile(
    r"^(\d{2}/\d{2}/\d{2})\s+FOREIGN SECURITY DIVIDEND\s+(.+)\s+([\d,]+\.\d+)\s+USD\b",
    re.IGNORECASE,
)

_CASH_DEPOSITS_LABEL = r"Cash, Money Funds,?\s+and Bank Deposits"
ASSET_CLASS_RE = re.compile(
    rf"({_CASH_DEPOSITS_LABEL}|Equities)\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})",
    re.IGNORECASE,
)
_CASH_SUMMARY_PAIR_RE = re.compile(
    rf"{_CASH_DEPOSITS_LABEL}\s+([\d,]+\.\d{{2}})\s+([\d,]+\.\d{{2}})",
    re.IGNORECASE,
)
_TOTAL_CASH_DOLLAR_RE = re.compile(
    r"TOTAL CASH, MONEY FUNDS(?:,)? AND BANK DEPOSITS\s+\$?\s*([\d,]+\.\d{2})\s+\$?\s*([\d,]+\.\d{2})",
    re.IGNORECASE,
)
_SWEEP_BNY_SUBTOTAL_RE = re.compile(
    r"BNY INSURED DEPOSITS\s+[\d,]+\.\d{2,4}\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})",
    re.IGNORECASE,
)
_SWEEP_DREYFUS_SUBTOTAL_RE = re.compile(
    r"DREYFUS TREAS(?:URY)?\s+SEC(?:URITIES)?(?:\s+CSH\s+INST\s+SHS)?\s+[\d,]+\.\d{2,4}\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})",
    re.IGNORECASE,
)
_MMF_OPENING_BALANCE_AMOUNT_RE = re.compile(
    r"Opening\s+Balance\s+([\d,]+\.\d{2})",
    re.IGNORECASE,
)
_MMF_CLOSING_BALANCE_AMOUNT_RE = re.compile(
    r"Closing\s+Balance.*?\$?\s*([\d,]+\.\d{2})",
    re.IGNORECASE,
)
SWEEP_OPENING_BALANCE_RE = re.compile(
    r"^(\d{2}/\d{2}/\d{2})\s+Opening Balance\s+([\d,]+\.\d{2})",
)
SWEEP_DETAIL_ACTIVITY_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{1,2})\s+(Deposit|Withdrawal)\s+(.+?)\s+"
    r"(-?[\d,]+\.\d{2})(?:\s+(-?[\d,]+\.\d{2}))?\s*$",
)

_WS = re.compile(r"\s+")

# Pershing FX rollup rows (not separate AV equity trades).
_FX_ROLLUP_DESCRIPTIONS = frozenset(
    {
        "EURO",
        "U S DOLLAR",
        "US DOLLAR",
        "BRITISH POUND",
        "SWISS FRANC",
        "CANADIAN DOLLAR",
        "JAPANESE YEN",
        "HONG KONG DOLLAR",
        "AUSTRALIAN DOLLAR",
    }
)


def _is_fx_rollup_trade(description: str, *, trade_ccy: str, settled_ccy: str) -> bool:
    if settled_ccy != "USD":
        return False
    head = _WS.sub(" ", description.strip()).upper()
    return head in _FX_ROLLUP_DESCRIPTIONS


def _norm(line: str) -> str:
    return _WS.sub(" ", line.strip())


_OCR_QUOTE_TRANS = str.maketrans(
    {
        "\u2018": " ",
        "\u2019": " ",
        "\u201c": " ",
        "\u201d": " ",
        "'": " ",
        '"': " ",
        "{": " ",
        "}": " ",
        "\u2014": "-",
        "\u2013": "-",
    }
)


def _normalize_ocr_line(line: str) -> str:
    s = line.translate(_OCR_QUOTE_TRANS)
    s = re.sub(r"^[\s'\"]+", "", s)
    return _norm(s)


def _strip_trade_ticker_tail(segment: str) -> str:
    """Pershing appends exchange ticker after USD on some avg-unit lines."""
    m = _TRADE_TICKER_TAIL_RE.match(segment.strip())
    if m is None:
        return segment
    return m.group("head")


def _is_average_unit_trade(description: str) -> bool:
    upper = description.upper()
    return "AVERAGE UNIT PRICE" in upper or bool(re.search(r"AVERAGE UNIT\b", upper))


def _complete_usd_trade_line(line: str) -> bool:
    first = _strip_trade_ticker_tail(_normalize_ocr_line(_activity_first_line(line)))
    return bool(
        TRADE_RE.match(first)
        or TRADE_AVG_RE.match(first)
        or TRADE_BIC_HEAD_RE.match(first)
    )


def _orphan_trade_ticker_token(line: str) -> str:
    s = _normalize_ocr_line(line.strip())
    m = re.match(r"([A-Z]{1,5})\b", s)
    return m.group(1) if m else ""


def _orphan_trade_ticker_tail(line: str) -> bool:
    s = _normalize_ocr_line(line.strip())
    if re.fullmatch(r"[A-Z]{1,5}", s):
        return True
    if s.endswith("TRANSACTION") and "PRICE" in s.upper():
        return True
    if re.search(r"DUE\s+BILLS", s, re.IGNORECASE) and "PRICE" in s.upper():
        return True
    return bool(
        re.fullmatch(
            r"[A-Z]{1,5}\s+(?:DUE\s+BILLS\s+)?(?:AVERAGE\s+UNIT\s+)?PRICE(?:\s+TRANSACTION)?",
            s,
            re.IGNORECASE,
        )
    )


_OCR_DATE_PART = r"[0O]?\d{1,2}"


def _parse_pershing_date(text: str) -> Date:
    cleaned = text.strip().replace("O", "0").replace("o", "0")
    month_s, day_s, year_s = cleaned.split("/")
    year = int(year_s) if len(year_s) >= 2 else 2026
    if year < 100:
        year += 2000
    return Date(year, int(month_s), int(day_s))


_DIVIDEND_OCR_HEAD_RE = re.compile(
    rf"(?:^|\s)({_OCR_DATE_PART}/{_OCR_DATE_PART}/{_OCR_DATE_PART})\s+"
    r".*?(?:CASH\s+DIVIDEND\s+RECEIVED|FOREIGN\s+SECURITY\s+DIVIDEND)",
    re.IGNORECASE,
)
_USD_AMOUNT_IN_LINE_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s+USD\b", re.IGNORECASE)


_OCR_VERTICAL_DIVIDEND_RE = re.compile(
    r"(?:CASH\s+DIVIDEND\s+RECEIVED|FOREIGN\s+SECURITY\s+DIVIDEND)\s+"
    r"(.+?)\s+([\d,]+(?:\.\d+)?)\s+USD\s+(?:(\w+)\s+)?(\d{1,2}/\d{1,2}/\d{1,2})",
    re.IGNORECASE | re.DOTALL,
)
_OCR_DIVIDEND_TICKER_SKIP = frozenset(
    {"USD", "PD", "RD", "SHRS", "COM", "INC", "NEW", "DEL", "CORP"}
)
_OCR_FDIC_SWEEP_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{1,2})\s+FDIC\s+(?:ELIGIBLE|INSURED)\s+BANK\s+BNY\s+INSURED\s+DEPOSITS\s+"
    r"(-?[\d,]+(?:\.\d+)?)\s+USD",
    re.IGNORECASE,
)
_BNY_SWEEP_VERB_AFTER_USD_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{1,2})[\s\S]{0,140}?BNY\s+INSURED\s+DEPOSITS\s+"
    r"(-?[\d,]+(?:\.\d+)?)\s+USD\s*(?:\n| )\s*(WITHDRAWAL|DEPOSIT)\b",
    re.IGNORECASE,
)
_OCR_FDIC_REINVEST_HE_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{1,2})\s+FDIC\s+INSURED\s+BANK\s+"
    r"[\s\S]{0,120}?INTEREST\s+REINVESTED\s+(-?[\d,]+(?:\.\d+)?)\s+USD",
    re.IGNORECASE,
)
_OCR_SCRAMBLED_AVG_TRADE_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{1,2})\s+(\d{1,2}/\d{1,2}/\d{1,2})\s+"
    r"(SOLD|PURCHASED)\s+(.+?)\s+"
    r"(-?[\d,]+\.\d+)\s+([\d,]+\.\d+)\s+(-?[\d,]+\.\d+)\s+USD\s+"
    r"([A-Z]{1,5})\s+(?:AVERAGE\s+UNIT\s+)?PRICE\s+TRANSACTION",
    re.IGNORECASE,
)
_OCR_FDIC_CASH_INTEREST_BC_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{1,2})\s+FDIC\s+ELIGIBLE\s+BANK\s+"
    r"[\s\S]{0,120}?BNY\s+INSURED\s+DEPOSITS\s+INTEREST\s+CREDITED\s+"
    r"([\d,]+(?:\.\d+)?)\s+USD",
    re.IGNORECASE,
)
_OCR_VERTICAL_FOREIGN_TAX_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{1,2})\s+FOREIGN\s+TAX\s+WITHHELD\s+AT\s+"
    r"[\s\S]{0,400}?(-[\d,]+(?:\.\d+)?)\s+USD",
    re.IGNORECASE,
)
FOREIGN_TAX_ACTIVITY_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{1,2})\s+FOREIGN\s+TAX\s+WITHHELD\s+AT\s+.+?\s+"
    r"(-[\d,]+\.\d+)\s+USD\s*$",
    re.IGNORECASE,
)
_OCR_FREE_CREDIT_INTEREST_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{1,2})\s+INTEREST\s+ON\s+FREE\s+CREDIT\s+"
    r"[\s\S]{0,500}?([\d,]+(?:\.\d+)?)\s+USD",
    re.IGNORECASE,
)
_OCR_PAPER_SUBSCRIPTION_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{1,2})[\s\n]+PAPER\s+DELIVERY[\s\n]+"
    r"PAPER\s+SUBSCRIPTION\s+(.+?)[\s\n]+(-[\d,]+(?:\.\d+)?)[\s\n]+USD",
    re.IGNORECASE,
)
_MMF_INCOME_SUMMARY_RE = re.compile(
    r"Money\s+Market\s+([\d,]+\.\d{2})",
    re.IGNORECASE,
)
_OCR_SHRS_DIVIDEND_LINE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{1,2}).*?"
    r"(\d+)\s+SHRS\s+(.+?)(?:\s+RD\s+\d{1,2}/\d{1,2})?(?:\s+PD)?\s*$",
    re.IGNORECASE,
)
_OCR_STANDALONE_AMOUNT = re.compile(r"^[\d,]+(?:\.\d+)?\s*$")
_OCR_TICKER_LINE = re.compile(r"^[A-Z]{1,5}\s*$")
_STITCH_SPURIOUS_ISIN = "US74347R6696"


def _ocr_fdic_movement_verb(blob: str, match: re.Match[str]) -> TxnType:
    start = match.start()
    tail = blob[start : min(len(blob), match.end() + 160)].upper()
    if re.search(r"\bWITHDRAWAL\b", tail):
        return TxnType.WITHDRAWAL
    if re.search(r"\bDEPOSIT\b", tail):
        return TxnType.DEPOSIT
    amount = _money_ocr(match.group(2))
    return TxnType.WITHDRAWAL if amount < 0 else TxnType.DEPOSIT


def _ocr_sweep_txn_key(txn_date: Date, amount: Decimal, txn_type: TxnType) -> tuple:
    return (txn_date, txn_type, amount.quantize(Decimal("0.01")))


def _apply_bny_sweep_verbs_from_statement_layout(
    txns: list[Txn],
    pages: list[str],
) -> list[Txn]:
    """Align BNY sweep HE types with DEPOSIT/WITHDRAWAL labels in OCR vertical layout."""
    blob = "\n".join(pages)
    verb_by_key: dict[tuple[Date, Decimal], TxnType] = {}
    for m in _BNY_SWEEP_VERB_AFTER_USD_RE.finditer(blob):
        dt = _parse_pershing_date(m.group(1))
        amt = abs(_money_ocr(m.group(2)))
        verb = m.group(3).upper()
        txn_type = TxnType.WITHDRAWAL if verb == "WITHDRAWAL" else TxnType.DEPOSIT
        verb_by_key[(dt, amt)] = txn_type
    if not verb_by_key:
        return txns
    out: list[Txn] = []
    for txn in txns:
        if txn.route != "av_unitized_fund":
            out.append(txn)
            continue
        key = (txn.date, abs(txn.amount).quantize(Decimal("0.01")))
        mapped = verb_by_key.get(key)
        if mapped is not None and mapped != txn.type:
            out.append(txn.model_copy(update={"type": mapped}))
        else:
            out.append(txn)
    return out


def _stitch_ocr_scrambled_trades(
    blob: str,
    *,
    period_end: Date,
    secmaster: AvSecurityMaster | None,
    statement_refs: dict[str, SecurityRef],
    router: ActivityRouter,
    client: ClientConfig,
    account_key: str,
) -> list[Txn]:
    """Trades where OCR puts the ticker after the USD amount (March scan layout)."""
    if "PRICE TRANSACTION" not in blob.upper():
        return []
    txns: list[Txn] = []
    account = client.accounts[account_key]
    for m in _OCR_SCRAMBLED_AVG_TRADE_RE.finditer(blob):
        settlement_dt = _parse_pershing_date(m.group(1))
        trade_dt = _parse_pershing_date(m.group(2))
        side = m.group(3)
        description = m.group(4).strip()
        qty = _money(m.group(5))
        price = _money(m.group(6))
        amount = abs(_money(m.group(7)))
        ticker = m.group(8).upper()
        sec, issue = _resolve_security(
            secmaster,
            description=description,
            ticker=ticker,
            statement_refs=statement_refs,
            context=description,
        )
        if issue is not None:
            continue
        txn_type = TxnType.BUY if side == "PURCHASED" else TxnType.SELL
        body = f"{description}\nAVERAGE UNIT PRICE TRANSACTION"
        txn_date = _de_trade_txn_date(
            account=account,
            side=side,
            description=body,
            trade_dt=trade_dt,
            settlement_dt=settlement_dt,
            trade_ccy="USD",
        )
        if account.de_transaction_date is not None:
            posting = _de_avg_buy_posting_date(
                settlement_dt=settlement_dt,
                trade_dt=trade_dt,
                description=body,
                side=side,
            )
            if posting is not None:
                txn_date = posting
        exchange = "OOTC" if sec.isin and not str(sec.isin).startswith("US") else "NYSE"
        activity_class = router.classify_trade()
        txns.append(
            Txn(
                date=txn_date,
                settle_date=settlement_dt,
                type=txn_type,
                description=description,
                security_ref=sec,
                quantity=abs(qty),
                price=abs(price),
                amount=amount,
                currency="USD",
                exchange=exchange,
                av_currency_pair="USD : USD",
                route=router.export_route(activity_class),
                activity_class=activity_class,
                source_ref=SourceRef(page=1, line_index=1, snippet=description[:240]),
            )
        )
    return txns


def _stitch_ocr_vertical_dividends(
    pages: list[str],
    pages_blob: str,
    *,
    period_end: Date,
    account: ClientAccount,
    secmaster: AvSecurityMaster | None,
    statement_refs: dict[str, SecurityRef],
    router: ActivityRouter,
) -> list[Txn]:
    """Dividends where OCR splits amount/ticker onto following lines."""
    lines = [_normalize_ocr_line(raw) for raw in pages_blob.splitlines()]
    txns: list[Txn] = []
    for idx, line in enumerate(lines):
        if "SHRS" not in line.upper():
            continue
        window = "\n".join(lines[max(0, idx - 4) : idx + 1]).upper()
        if "DIVIDEND" not in window and " PD" not in line.upper():
            continue
        if any(x in line.upper() for x in ("PURCHASED", "SOLD")):
            continue
        parsed = _try_parse_dividend_ocr(line)
        if parsed is not None:
            continue
        m = _OCR_SHRS_DIVIDEND_LINE.search(line)
        if m is None:
            qty_m = re.search(
                r"(\d+)\s+SHRS\s+(.+?)(?:\s+RD\s+\d{1,2}/\d{1,2})?(?:\s+PD)?\s*$",
                line,
                re.I,
            )
            if qty_m is None:
                continue
            body = f"{qty_m.group(1)} SHRS {qty_m.group(2)}"
            txn_date = _dividend_pay_date_from_context(lines, idx)
        else:
            body = f"{m.group(2)} SHRS {m.group(3)}"
            txn_date = _dividend_pay_date_from_context(lines, idx) or _parse_pershing_date(
                m.group(1)
            )
        if txn_date is None:
            continue
        amount: Decimal | None = None
        inline_usd = _USD_AMOUNT_IN_LINE_RE.findall(line)
        if inline_usd:
            amount = abs(_money_ocr(inline_usd[-1]))
        ticker = ""
        for nxt in lines[idx + 1 : idx + 12]:
            token = nxt.strip()
            if not token:
                continue
            if re.search(r"\bSHRS\b", token, re.IGNORECASE):
                break
            if amount is None and _OCR_STANDALONE_AMOUNT.match(token):
                amount = _money_ocr(token)
            elif (
                not ticker
                and _OCR_TICKER_LINE.match(token)
                and token.upper() not in _OCR_DIVIDEND_TICKER_SKIP
            ):
                ticker = token
        if amount is None or amount <= 0:
            continue
        if not ticker:
            ticker = _extract_ticker(body)
        tick_guess = ticker or _extract_ticker(body)
        hold_ref = _security_from_holdings_text(body + " " + line, statement_refs)
        if hold_ref is not None and hold_ref.ticker:
            ticker = hold_ref.ticker
            tick_guess = ticker
        window_blob = "\n".join(lines[max(0, idx - 6) : idx + 6])
        pay_dt = _dividend_pay_date_from_window(window_blob)
        process_dt = _dividend_process_date(
            description=body,
            pages=pages,
            amount=amount,
            ticker=tick_guess,
            fallback=txn_date,
        )
        txn_date = _resolve_dividend_txn_date(
            account=account,
            period_end=period_end,
            process=process_dt,
            pay=pay_dt,
            description=body,
        )
        ticker_key = ticker.upper() if ticker else ""
        if ticker_key and ticker_key in statement_refs:
            sec = statement_refs[ticker_key]
            issue = None
        else:
            sec, issue = _resolve_security(
                secmaster,
                description=body + " " + line,
                ticker=ticker,
                statement_refs=statement_refs,
                context=f"{window}\n{ticker}\n{amount}",
            )
        if hold_ref is not None:
            sec = hold_ref
            issue = None
        if issue is not None:
            continue
        if str(sec.isin or "") == _STITCH_SPURIOUS_ISIN:
            continue
        if not _body_matches_security(body, sec, ocr_ticker=ticker):
            continue
        exchange = "OOTC" if sec.isin and not str(sec.isin).startswith("US") else "NYSE"
        activity_class = router.classify_dividend(body)
        txns.append(
            Txn(
                date=txn_date,
                type=TxnType.DIVIDEND,
                description=body,
                security_ref=sec,
                quantity=Decimal("0"),
                price=Decimal("0"),
                amount=amount,
                currency="USD",
                exchange=exchange,
                av_currency_pair="USD : USD",
                route=router.export_route(activity_class),
                activity_class=activity_class,
                source_ref=SourceRef(page=1, line_index=idx + 1, snippet=line[:240]),
            )
        )
    return txns


def _append_ocr_bc_cash(
    txns: list[Txn],
    *,
    txn_date: Date,
    amount: Decimal,
    description: str,
    router: ActivityRouter,
    client: ClientConfig,
    account_key: str,
    export_context: AVExportContext,
    snippet: str,
    activity_class: str | None = None,
) -> None:
    activity_class = activity_class or router.classify_cash_line(description.split("\n", 1)[0])
    export_template = router.export_route(activity_class)
    if not export_template or not router.exports_to_bc_ledger(activity_class):
        return
    txn_type = TxnType.WITHDRAWAL if amount < 0 else TxnType.DEPOSIT
    txns.append(
        _bank_cash_txn(
            txn_date=txn_date,
            amount=amount,
            description=description,
            txn_type=txn_type,
            page=1,
            line_index=1,
            snippet=snippet[:240],
            export_context=export_context,
            client=client,
            account_key=account_key,
            export_template=export_template,
        ).model_copy(update={"activity_class": activity_class})
    )


def _parse_ocr_vertical_activity(
    pages: list[str],
    *,
    period_end: Date,
    secmaster: AvSecurityMaster | None,
    overlay: dict[str, LookupOverlayRow] | None,
    statement_refs: dict[str, SecurityRef],
    router: ActivityRouter,
    client: ClientConfig,
    account_key: str,
    export_context: AVExportContext,
    snapshot_names: SnapshotFundNameIndex | None = None,
) -> list[Txn]:
    overlay = overlay or {}
    """Recover dividends and FDIC sweep lines from vertical OCR statement layout."""
    blob = "\n".join(pages)
    txns: list[Txn] = []
    upper = blob.upper()
    if not any(
        x in upper
        for x in (
            "CASH DIVIDEND",
            "FDIC",
            "FOREIGN TAX",
            "FREE CREDIT",
            "PAPER SUBSCRIPTION",
        )
    ):
        return txns
    for m in _OCR_VERTICAL_DIVIDEND_RE.finditer(blob):
        span = m.group(0)
        span_upper = span.upper()
        if (
            span_upper.count("CASH DIVIDEND RECEIVED")
            + span_upper.count("FOREIGN SECURITY DIVIDEND")
            > 1
        ):
            continue
        body = _normalize_ocr_line(m.group(1))
        amount = abs(_money_ocr(m.group(2)))
        if amount <= 0 or not _amount_in_text(amount, span):
            continue
        ticker = (m.group(3) or "").strip()
        if ticker.upper() in _OCR_DIVIDEND_TICKER_SKIP:
            ticker = ""
        process_dt = _parse_pershing_date(m.group(4))
        pay_dt = _dividend_pay_date_from_window(body)
        txn_date = _resolve_dividend_txn_date(
            account=client.accounts[account_key],
            period_end=period_end,
            process=process_dt,
            pay=pay_dt,
            description=body,
        )
        hold_ref = _security_from_holdings_text(body, statement_refs)
        if hold_ref is not None:
            sec = hold_ref
            issue = None
        else:
            sec, issue = _resolve_security(
                secmaster,
                description=body,
                ticker=ticker,
                statement_refs=statement_refs,
                context=body,
            )
        if issue is not None:
            continue
        if hold_ref is None and not _body_matches_security(body, sec):
            continue
        line_index = blob[: m.start()].count("\n") + 1
        exchange = "OOTC" if sec.isin and not str(sec.isin).startswith("US") else "NYSE"
        activity_class = router.classify_dividend(body)
        txns.append(
            Txn(
                date=txn_date,
                type=TxnType.DIVIDEND,
                description=body,
                security_ref=sec,
                quantity=Decimal("0"),
                price=Decimal("0"),
                amount=amount,
                currency="USD",
                exchange=exchange,
                av_currency_pair="USD : USD",
                route=router.export_route(activity_class),
                activity_class=activity_class,
                source_ref=SourceRef(
                    page=1,
                    line_index=line_index,
                    snippet=span.strip()[:240],
                ),
            )
        )

    if _unitized_sweep_detail_enabled(client.accounts[account_key]):
        ocr_sweep_keys: set[tuple] = set()
        for m in _OCR_FDIC_SWEEP_RE.finditer(blob):
            txn_date = _parse_pershing_date(m.group(1))
            amount = _money_ocr(m.group(2))
            notional = abs(amount)
            if notional == 0:
                continue
            body = m.group(0).strip()
            txn_type = _ocr_fdic_movement_verb(blob, m)
            key = _ocr_sweep_txn_key(txn_date, notional, txn_type)
            if key in ocr_sweep_keys:
                continue
            ocr_sweep_keys.add(key)
            activity_class = "bank_sweep"
            txns.append(
                _unitized_sweep_txn(
                    txn_date=txn_date,
                    amount=notional,
                    description=body,
                    txn_type=txn_type,
                    page=1,
                    line_index=1,
                    snippet=body[:240],
                    activity_class=activity_class,
                    export_template="av_unitized_fund",
                    client=client,
                    account_key=account_key,
                    secmaster=secmaster,
                    overlay=overlay,
                    snapshot_names=snapshot_names,
                )
            )
        for m in _OCR_FDIC_REINVEST_HE_RE.finditer(blob):
            txn_date = _parse_pershing_date(m.group(1))
            notional = abs(_money_ocr(m.group(2)))
            if notional == 0:
                continue
            txns.append(
                _unitized_sweep_txn(
                    txn_date=txn_date,
                    amount=notional,
                    description=_FDIC_HE_REINVEST_NOTES,
                    txn_type=TxnType.DEPOSIT,
                    page=1,
                    line_index=1,
                    snippet=m.group(0)[:240],
                    activity_class="sweep_interest_reinvest",
                    export_template="av_unitized_fund",
                    client=client,
                    account_key=account_key,
                    secmaster=secmaster,
                    overlay=overlay,
                    snapshot_names=snapshot_names,
                )
            )
    txns.extend(
        _stitch_ocr_scrambled_trades(
            blob,
            period_end=period_end,
            secmaster=secmaster,
            statement_refs=statement_refs,
            router=router,
            client=client,
            account_key=account_key,
        )
    )
    txns.extend(
        _stitch_ocr_vertical_dividends(
            pages,
            blob,
            period_end=period_end,
            account=client.accounts[account_key],
            secmaster=secmaster,
            statement_refs=statement_refs,
            router=router,
        )
    )
    acct = client.accounts[account_key]
    if acct.ocr_fdic_sweep_interest:
        if _unitized_sweep_detail_enabled(acct):
            for m in _OCR_FDIC_CASH_INTEREST_BC_RE.finditer(blob):
                txn_date = _parse_pershing_date(m.group(1))
                notional = abs(_money_ocr(m.group(2)))
                if notional == 0:
                    continue
                desc = _FDIC_BC_INTEREST_NOTES
                _append_ocr_bc_cash(
                    txns,
                    txn_date=txn_date,
                    amount=notional,
                    description=desc,
                    router=router,
                    client=client,
                    account_key=account_key,
                    export_context=export_context,
                    snippet=m.group(0),
                    activity_class="interest_income",
                )
    if acct.ocr_foreign_tax_cash_activity:
        for m in _OCR_VERTICAL_FOREIGN_TAX_RE.finditer(blob):
            txn_date = _parse_pershing_date(m.group(1))
            amount = _money_ocr(m.group(2))
            _append_ocr_bc_cash(
                txns,
                txn_date=txn_date,
                amount=amount,
                description="FOREIGN TAX WITHHELD AT\nTHE SOURCE",
                router=router,
                client=client,
                account_key=account_key,
                export_context=export_context,
                snippet=m.group(0)[:240],
                activity_class="cash_transfer",
            )
        for m in _OCR_FREE_CREDIT_INTEREST_RE.finditer(blob):
            txn_date = _parse_pershing_date(m.group(1))
            notional = abs(_money_ocr(m.group(2)))
            _append_ocr_bc_cash(
                txns,
                txn_date=txn_date,
                amount=notional,
                description="INTEREST ON FREE CREDIT",
                router=router,
                client=client,
                account_key=account_key,
                export_context=export_context,
                snippet=m.group(0)[:240],
                activity_class="interest_income",
            )
        for m in _OCR_PAPER_SUBSCRIPTION_RE.finditer(blob):
            txn_date = _parse_pershing_date(m.group(1))
            amount = _money_ocr(m.group(3))
            sub_id = m.group(2).strip()
            body = (
                f"{txn_date.strftime('%m/%d/%y')} PAPER DELIVERY "
                f"PAPER SUBSCRIPTION {sub_id} {amount} USD"
            )
            _append_ocr_bc_cash(
                txns,
                txn_date=txn_date,
                amount=amount,
                description=body,
                router=router,
                client=client,
                account_key=account_key,
                export_context=export_context,
                snippet=body[:240],
                activity_class="cash_transfer",
            )
    return txns


def _try_parse_dividend_ocr(line: str) -> tuple[Date, str, Decimal] | None:
    norm = _normalize_ocr_line(line)
    if "DIVIDEND" not in norm.upper():
        return None
    head = _DIVIDEND_OCR_HEAD_RE.search(norm)
    if head is None:
        return None
    amounts = _USD_AMOUNT_IN_LINE_RE.findall(norm)
    if not amounts:
        return None
    amount = _money_ocr(amounts[-1])
    txn_date = _parse_pershing_date(head.group(1))
    return txn_date, norm, amount


def _money(raw: str) -> Decimal:
    return Decimal(raw.replace(",", "").replace("$", ""))


def _money_ocr(raw: str) -> Decimal:
    token = (
        raw.replace(",", "")
        .replace("$", "")
        .strip()
        .translate(str.maketrans("OolIS", "00115"))
    )
    if not token:
        return Decimal("0")
    if "." in token:
        if m := re.fullmatch(r"(\d)\.(\d{3})(\d{2})", token):
            return Decimal(f"{m.group(1)}{m.group(2)}.{m.group(3)}")
        return Decimal(token)
    if token.isdigit() and len(token) > 4:
        return Decimal(f"{token[:-2]}.{token[-2:]}")
    return Decimal(token)


def _parse_period_dates(text: str) -> tuple[Date, Date]:
    m = PERIOD_RE.search(text)
    if not m:
        return Date(2000, 1, 1), Date(2000, 1, 31)
    return _parse_header_date(m.group(1)), _parse_header_date(m.group(2))


def _parse_header_date(text: str) -> Date:
    from datetime import datetime

    return datetime.strptime(text.strip(), "%B %d, %Y").date()


def _holdings_cusip_supplemental_only(
    *,
    isin: str,
    ticker: str,
    snapshot_symbols: SnapshotSymbolIndex | None,
) -> bool:
    """True when security is identified by ISIN and/or statement/snapshot symbol (not CUSIP-only)."""
    if isin and isin_is_valid(isin):
        return True
    tick = (ticker or "").strip().upper()
    if not tick:
        return False
    if snapshot_symbols is not None and snapshot_symbols.isin_for_symbol(tick):
        return True
    return True


def _build_holdings_index(
    pages: list[str],
    *,
    snapshot_symbols: SnapshotSymbolIndex | None = None,
) -> dict[str, SecurityRef]:
    """Map statement tickers to CUSIP/ISIN from Portfolio Holdings blocks.

    Each equity is a short block: description (optional inline ISIN), then
    ``Security Identifier: TICKER``, then ``CUSIP: …``. ISIN must not carry
    across blocks — only foreign names tend to include ISIN on the description line.
    """
    by_ticker: dict[str, SecurityRef] = {}
    current_name = ""
    current_isin = ""
    current_cusip = ""
    current_ticker = ""

    def _commit() -> None:
        nonlocal current_name, current_isin, current_cusip, current_ticker
        if not current_ticker or current_ticker in by_ticker:
            return
        by_ticker[current_ticker] = SecurityRef(
            name=current_name or current_ticker,
            cusip=current_cusip or None,
            isin=current_isin or None,
            ticker=current_ticker,
            symbol=current_ticker,
        )

    for blob in pages:
        for raw in blob.splitlines():
            line = _norm(raw)
            if not line or line.startswith("Portfolio Holdings"):
                continue
            if m := HOLDING_TICKER_RE.search(line):
                current_ticker = m.group(1)
                current_cusip = ""
                continue
            if m := HOLDING_CUSIP_RE.search(line):
                supplemental = _holdings_cusip_supplemental_only(
                    isin=current_isin,
                    ticker=current_ticker,
                    snapshot_symbols=snapshot_symbols,
                )
                val = _record_cusip(
                    m.group(1),
                    snippet=line,
                    emit_unverified_review=not supplemental,
                )
                current_cusip = val or m.group(1)
                if current_ticker:
                    _commit()
                    current_ticker = ""
                    current_name = ""
                    current_isin = ""
                    current_cusip = ""
                continue
            if "Dividend Option:" in line:
                continue
            if (" COM" in line or " INC" in line or " CORP" in line or " SHS" in line) and (
                "Security Identifier" not in line and "CUSIP" not in line
            ):
                current_name = line.split("ISIN#")[0].strip()
                current_isin = ""
                if m := HOLDING_ISIN_RE.search(line):
                    current_isin = _record_isin(m.group(1), snippet=line)
    return by_ticker


def _activity_lines(pages: list[str]) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    in_activity = False
    for page_no, blob in enumerate(pages, start=1):
        for line_index, raw in enumerate(blob.splitlines(), start=1):
            s = _norm(raw)
            if s.startswith("Transactions by Type of Activity"):
                in_activity = True
                continue
            if s.startswith("Cash Not Yet Received") or s.startswith("Income and Expense Summary"):
                in_activity = False
            if s.startswith("Portfolio Holdings") or s.startswith("Message Center"):
                in_activity = False
            if not in_activity:
                continue
            if s.startswith("Process/") or s.startswith("Settlement Transaction"):
                continue
            if s.startswith("Securities Bought") or s.startswith("Dividends and Interest"):
                continue
            if s.startswith("Total ") and "USD" not in s:
                continue
            if not s:
                continue
            if re.match(r"Page\s+\d+\s+of\s+\d+", s, re.IGNORECASE):
                continue
            if s.startswith("Account Number:"):
                continue
            if re.match(r"[A-Za-z]+ \d{1,2}, \d{4}\s*-\s*", s):
                continue
            if s.startswith("B00") and "CSF" in s:
                continue
            out.append((page_no, line_index, s))
    return out


def _activity_first_line(line: str) -> str:
    return line.split("\n", 1)[0]


def _line_starts_activity(line: str) -> bool:
    first = _activity_first_line(line)
    return bool(
        TRADE_RE.match(_normalize_ocr_line(first))
        or TRADE_AVG_RE.match(_normalize_ocr_line(first))
        or TRADE_BIC_HEAD_RE.match(_normalize_ocr_line(first))
        or CASH_USD_RE.match(first)
        or DIVIDEND_RE.match(first)
        or DIVIDEND_SIMPLE_RE.match(first)
        or FOREIGN_DIVIDEND_RE.match(first)
        or FOREIGN_TAX_ACTIVITY_RE.match(_normalize_ocr_line(first))
        or _try_parse_dividend_ocr(first) is not None
        or _try_parse_dividend_ocr(line) is not None
    )


def _normalize_bic_trade_segment(segment: str) -> str:
    if "BIC CODE" not in segment.upper():
        return segment
    return re.sub(
        r"(BIC CODE)\s+"
        r"(?:(?:PRSHUS33A|[A-Z]{2,6}:[A-Z]{2})\s+\S+\s+)*(?:\S+\s+){0,14}?(?=-?\d[\d,]*\.\d)",
        r"\1 ",
        segment,
        count=1,
        flags=re.IGNORECASE,
    )


def _match_trade_on_segment(segment: str) -> re.Match[str] | None:
    segment = _strip_trade_ticker_tail(_normalize_ocr_line(segment))
    bic_ready = _normalize_bic_trade_segment(segment)
    return (
        TRADE_RE.match(segment)
        or TRADE_AVG_RE.match(segment)
        or TRADE_BIC_HEAD_RE.match(segment)
        or TRADE_BIC_HEAD_RE.match(bic_ready)
    )


def _match_trade(line: str) -> re.Match[str] | None:
    for segment in line.split("\n"):
        if m := _match_trade_on_segment(segment):
            return m
    first = _activity_first_line(line)
    return _match_trade_on_segment(first)


def _isin_near_description(blob: str, description: str) -> str:
    needle = description[:40].upper()
    idx = blob.upper().find(needle)
    if idx < 0:
        return ""
    window = blob[max(0, idx - 400) : idx + 250]
    return _isin_from_text(window)


def _isin_usd_settlement_in_blob(blob: str, isin: str) -> Decimal | None:
    if not isin:
        return None
    pat = re.compile(
        rf"ISIN#?\s*{re.escape(isin)}.*?([\d,]+(?:\.\d+)?)\s+USD",
        re.IGNORECASE | re.DOTALL,
    )
    m = pat.search(blob)
    if m is None:
        return None
    return abs(_money(m.group(1)))


def _usd_settlement_near_trade(
    blob: str, *, isin: str, description: str, quantity: Decimal
) -> Decimal | None:
    if not blob:
        return None
    needles = [description[:80].strip()]
    if isin:
        needles.append(f"ISIN#{isin}")
    upper = blob.upper()
    idx = -1
    for needle in needles:
        if not needle:
            continue
        pos = upper.find(needle.upper())
        if pos >= 0 and (idx < 0 or pos < idx):
            idx = pos
    if idx < 0:
        return None
    window = blob[idx : idx + 520]
    usd = _foreign_usd_amount_from_block(window)
    if usd is not None:
        return usd
    qty_s = f"{quantity:.4f}".rstrip("0").rstrip(".")
    qty_pat = re.compile(
        rf"{re.escape(qty_s)}(?:\s+[\d,]+\.\d+){{0,2}}\s+(-?[\d,]+\.\d+)\s+USD",
        re.IGNORECASE,
    )
    if m := qty_pat.search(window):
        return abs(_money(m.group(1)))
    return None


def _foreign_usd_amount_from_block(block: str) -> Decimal | None:
    for segment in block.split("\n"):
        s = segment.strip()
        if bm := BIC_USD_RE.match(s):
            return abs(_money(bm.group(2)))
        if tm := FOREIGN_TRADE_USD_TAIL_RE.search(s):
            return abs(_money(tm.group(1)))
    if um := FINAL_USD_IN_BLOCK_RE.search(block):
        return abs(_money(um.group(1)))
    return None


def _merge_trade_continuation(prev: str, line: str) -> bool:
    cont = line.strip()
    if not cont:
        return False
    if BIC_USD_RE.match(cont):
        return True
    upper = cont.upper()
    if upper.startswith("YOUR BROKER ACTED AS AGENT"):
        return True
    if "BIC CODE" in upper and "USD" in upper:
        return True
    if re.match(r"^[A-Z0-9]{2,6}:[A-Z]{2}\b", cont):
        return True
    if cont.startswith("ICEOFR"):
        return True
    if re.match(r"^[A-Z]{1,5}\s+PRSHUS33A\b", cont, re.IGNORECASE):
        return bool(
            TRADE_BIC_HEAD_RE.match(_activity_first_line(prev))
            or "BIC CODE" in prev.upper()
        )
    return False


def _merge_continuations(lines: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    merged: list[tuple[int, int, str]] = []
    for page_no, line_index, line in lines:
        if _line_starts_activity(line):
            merged.append((page_no, line_index, line))
            continue
        if merged and re.fullmatch(r"[A-Z]{1,5}", line):
            p, i, prev = merged[-1]
            merged[-1] = (p, i, f"{prev} {line}")
            continue
        if merged and line.endswith("TRANSACTION"):
            p, i, prev = merged[-1]
            merged[-1] = (p, i, f"{prev} {line}")
            continue
        prev_line = merged[-1][2] if merged else ""
        if merged and _match_trade(prev_line) and _merge_trade_continuation(prev_line, line):
            p, i, prev = merged[-1]
            merged[-1] = (p, i, f"{prev}\n{line}")
            continue
        if merged and _complete_usd_trade_line(prev_line) and _orphan_trade_ticker_tail(line):
            tick = _orphan_trade_ticker_token(line)
            if tick and tick not in prev_line.split():
                p, i, prev = merged[-1]
                merged[-1] = (p, i, f"{prev}\n{tick}")
            continue
        if merged:
            p, i, prev = merged[-1]
            merged[-1] = (p, i, f"{prev}\n{line}")
            continue
        if BIC_USD_RE.match(line) or TRADE_RE.match(line):
            merged.append((page_no, line_index, line))
    return merged


_STATEMENT_PB_CUSIP_RE = re.compile(r"\bPB\s+\d+\s+([0-9A-Z]{8,9})\b", re.IGNORECASE)


def _statement_bic_ticker(block: str) -> str:
    for segment in block.split("\n"):
        s = segment.strip()
        if m := re.match(r"^([A-Z]{1,5})\s+PRSHUS33A\b", s, re.IGNORECASE):
            return m.group(1).upper()
    return ""


def _statement_printed_cusip(block: str) -> str:
    """CUSIP explicitly printed on the activity line (not Pershing PB routing tokens)."""
    for segment in block.split("\n"):
        if m := HOLDING_CUSIP_RE.search(segment):
            return m.group(1).strip().upper()
    return ""


def _cusip_tokens_equal(a: str, b: str) -> bool:
    aa = a.replace("-", "").strip().upper()
    bb = b.replace("-", "").strip().upper()
    if not aa or not bb:
        return False
    return aa == bb


def _security_statement_conflict(
    *,
    block: str,
    sec: SecurityRef,
    statement_refs: dict[str, SecurityRef],
) -> str | None:
    stmt_isin = _isin_from_text(block)
    if stmt_isin and sec.isin and stmt_isin.upper() != str(sec.isin).upper():
        return f"statement ISIN {stmt_isin} disagrees with resolved {sec.isin}"
    stmt_cusip = _statement_printed_cusip(block)
    stmt_tick = _statement_bic_ticker(block)
    if not stmt_cusip and stmt_tick and stmt_tick in statement_refs:
        stmt_cusip = (statement_refs[stmt_tick].cusip or "").strip().upper()
    resolved_cusip = (sec.cusip or "").replace("-", "").strip().upper()
    if stmt_cusip and resolved_cusip and not _cusip_tokens_equal(stmt_cusip, resolved_cusip):
        return f"statement CUSIP {stmt_cusip} disagrees with resolved {resolved_cusip}"
    return None


def _extract_ticker(description: str) -> str:
    skip = frozenset(
        {
            "SOLD",
            "USD",
            "INC",
            "COM",
            "NEW",
            "DEL",
            "CORP",
            "PRICE",
            "UNIT",
            "PD",
            "RD",
            "SHRS",
            "BIC",
        }
    )
    for pattern in (
        r"Security Identifier:\s*(\S+)",
        r"(?m)^([A-Z]{1,5})\s+PRSHUS33A\b",
        r"\b([A-Z]{1,5})\s+PRICE TRANSACTION\b",
        r"\b([A-Z]{1,5})\s+TRANSACTION\b",
        r"\bUSD\s+([A-Z]{1,5})\b",
    ):
        m = re.search(pattern, description, re.IGNORECASE)
        if m and m.group(1).upper() not in skip:
            return m.group(1).upper()
    tokens = description.replace(",", " ").split()
    for token in reversed(tokens):
        if re.fullmatch(r"[A-Z]{1,5}", token) and token not in skip:
            return token
    return ""


def _record_isin(
    raw: str,
    *,
    snippet: str,
    issues: list[ExtractionIssue] | None = None,
    page: int = 0,
    line_index: int = 0,
) -> str:
    lookup = pershing_identifier_av_lookup()
    outcome = validate_isin(raw, lookup=lookup)
    stats = pershing_identifier_stats()
    issue: ExtractionIssue | None = None
    if outcome.unverified:
        ref = SourceRef(
            page=max(page, 1), line_index=line_index, snippet=snippet[:240]
        )
        issue = ExtractionIssue(
            code="isin_unverified",
            message=(
                f"ISIN {raw!r} checksum OK but not verified in AV "
                "(no unique SecMaster/snapshot repair)"
            ),
            source_ref=ref,
        )
        if issues is not None:
            issues.append(issue)
    elif outcome.invalid:
        ref = SourceRef(
            page=max(page, 1), line_index=line_index, snippet=snippet[:240]
        )
        issue = ExtractionIssue(
            code="isin_invalid",
            message=f"ISIN {raw!r} failed validation or OCR repair is ambiguous",
            source_ref=ref,
        )
        if issues is not None:
            issues.append(issue)
    stats.record_isin(outcome, issue=issue if issues is None else None)
    if issue is not None and issues is None:
        stats.extraction_issues.append(issue)
    return outcome.value or ""


def _record_cusip(
    raw: str,
    *,
    snippet: str,
    issues: list[ExtractionIssue] | None = None,
    page: int = 0,
    line_index: int = 0,
    emit_unverified_review: bool = True,
) -> str:
    token = raw.strip().upper()
    if len(token) == 8 and re.match(r"^[0-9A-Z]{8}$", token):
        token = f"{token}{cusip_check_digit(token)}"
    lookup = pershing_identifier_av_lookup()
    outcome = validate_cusip(token, lookup=lookup)
    stats = pershing_identifier_stats()
    issue: ExtractionIssue | None = None
    if outcome.unverified and emit_unverified_review:
        ref = SourceRef(
            page=max(page, 1), line_index=line_index, snippet=snippet[:240]
        )
        issue = ExtractionIssue(
            code="cusip_unverified",
            message=(
                f"CUSIP {raw!r} checksum OK but not verified in AV "
                "(no unique SecMaster repair)"
            ),
            source_ref=ref,
        )
        if issues is not None:
            issues.append(issue)
    elif outcome.invalid:
        ref = SourceRef(
            page=max(page, 1), line_index=line_index, snippet=snippet[:240]
        )
        issue = ExtractionIssue(
            code="cusip_invalid",
            message=f"CUSIP {raw!r} failed validation or OCR repair is ambiguous",
            source_ref=ref,
        )
        if issues is not None:
            issues.append(issue)
    stats.record_cusip(
        outcome,
        issue=issue if issues is None else None,
        review_issue=emit_unverified_review,
    )
    if issue is not None and issues is None:
        stats.extraction_issues.append(issue)
    return outcome.value or ""


def _isin_from_text(text: str, issues: list[ExtractionIssue] | None = None) -> str:
    m = ISIN_INLINE_RE.search(text)
    if not m:
        return ""
    return _record_isin(m.group(1), snippet=text, issues=issues)


def _pick_av_record(secmaster: AvSecurityMaster, isin: str, description: str) -> AvRecord:
    from statement_pipeline.reference.av_secmaster import _pick

    cs = secmaster.idx_i[isin]
    return _pick(cs, description, "Common Stock")


def _dividend_trailing_symbol(block: str) -> str:
    if re.search(r"\bHEI\s+A\b", block, re.I):
        return "HEI/A"
    if m := re.search(r"USD\s+([A-Z]{1,5}(?:/[A-Z])?)\s*$", block, re.I | re.M):
        return m.group(1).upper()
    if m := re.search(
        r"PD\s+\d{1,2}/\d{1,2}/\d{2,4}\s+[\d,.]+\s+USD\s+([A-Z]{1,5}(?:/[A-Z])?)\b",
        block,
        re.I,
    ):
        return m.group(1).upper()
    return ""


def _dividend_snapshot_symbol(*, div_hint: str, ticker: str, block: str) -> str:
    """Snapshot symbol for dividend security priming (hint vs name ticker)."""
    if div_hint and ticker and div_hint.upper() != ticker.upper():
        if re.search(rf"\b{re.escape(ticker.upper())}\b", block.upper()):
            return ticker
    return div_hint or ticker


def _reconcile_dividend_security(
    primed: SecurityRef | None,
    resolved: SecurityRef,
    *,
    hint_corrected: bool,
) -> SecurityRef:
    """When trailing USD symbol bleed was overridden, prefer holdings/security text."""
    if primed is None:
        return resolved
    if not hint_corrected:
        return primed
    if resolved.isin and primed.isin and resolved.isin != primed.isin:
        return resolved
    if resolved.cusip and primed.cusip and resolved.cusip != primed.cusip:
        return resolved
    return primed


def _dividend_hint_was_corrected(*, div_hint: str, ticker: str, block: str) -> bool:
    if not div_hint or not ticker or div_hint.upper() == ticker.upper():
        return False
    return bool(re.search(rf"\b{re.escape(ticker.upper())}\b", block.upper()))


def _security_from_snapshot_symbol_hint(
    *,
    symbol: str,
    description: str,
    secmaster: AvSecurityMaster | None,
    snapshot_symbols: SnapshotSymbolIndex | None,
) -> SecurityRef | None:
    if not symbol or snapshot_symbols is None or secmaster is None:
        return None
    isin = snapshot_symbols.isin_for_symbol(symbol)
    if not isin or isin not in secmaster.idx_i:
        return None
    rec = _pick_av_record(secmaster, isin, description)
    return SecurityRef(
        name=rec.name or description[:120],
        isin=isin,
        cusip=rec.cusip,
        ticker=None,
        symbol=None,
    )


def _finalize_de_security_ref(
    sec: SecurityRef,
    *,
    description: str,
    block: str,
    secmaster: AvSecurityMaster | None,
    snapshot_symbols: SnapshotSymbolIndex | None,
    source_ref: SourceRef,
) -> tuple[SecurityRef, list[ExtractionIssue]]:
    resolved = resolve_av_equity_export_symbol(
        isin=str(sec.isin or ""),
        cusip=str(sec.cusip or ""),
        description=description,
        secmaster=secmaster,
        snapshot_symbols=snapshot_symbols,
        statement_block=block,
    )
    extra: list[ExtractionIssue] = []
    symbol = resolved.symbol
    if not symbol:
        extra.append(
            ExtractionIssue(
                code="unresolved_symbol",
                message=f"no AV symbol for ISIN {sec.isin or 'unknown'}",
                source_ref=source_ref,
            )
        )
        symbol = _statement_bic_ticker(block) or _extract_ticker(block) or (sec.ticker or "")
    elif resolved.unresolved:
        extra.append(
            ExtractionIssue(
                code="unresolved_symbol",
                message=(
                    f"AV symbol from statement exchange {symbol!r} "
                    f"(ISIN {sec.isin or 'unknown'})"
                ),
                source_ref=source_ref,
            )
        )
    if symbol:
        sec = sec.model_copy(update={"ticker": symbol, "symbol": symbol})
    return sec, extra


def _resolve_security(
    secmaster: AvSecurityMaster | None,
    *,
    description: str,
    ticker: str,
    statement_refs: dict[str, SecurityRef],
    context: str = "",
    issues: list[ExtractionIssue] | None = None,
) -> tuple[SecurityRef, ExtractionIssue | None]:
    isin = _isin_from_text(description, issues) or _isin_from_text(context, issues)
    cusip = ""
    if ticker and ticker in statement_refs:
        ref = statement_refs[ticker]
        isin = isin or (ref.isin or "")
        cusip = ref.cusip or ""
    sec = SecurityRef(
        name=description[:120],
        isin=isin or None,
        cusip=cusip or None,
        ticker=ticker or None,
        symbol=ticker or None,
    )
    if secmaster:
        if isin and isin in secmaster.idx_i:
            rec = _pick_av_record(secmaster, isin, description)
            sec = sec.model_copy(
                update={
                    "cusip": rec.cusip or sec.cusip,
                    "name": rec.name or sec.name,
                }
            )
        elif not isin and (cusip or ticker):
            match = secmaster.match_security(cusip, "", ticker, description, "Common Stock")
            if match.av and match.av.isin:
                sec = sec.model_copy(
                    update={
                        "isin": match.av.isin,
                        "cusip": match.av.cusip or sec.cusip,
                        "name": match.av.name or sec.name,
                    }
                )
                isin = match.av.isin
    if not sec.isin:
        return sec, ExtractionIssue(
            code="unresolved_isin",
            message=f"no ISIN on statement or AV SecMaster for: {description[:80]}",
            source_ref=SourceRef(page=1, snippet=description[:200]),
        )
    return sec, None


def _bank_cash_txn(
    *,
    txn_date: Date,
    amount: Decimal,
    description: str,
    txn_type: TxnType,
    page: int,
    line_index: int,
    snippet: str,
    export_context: AVExportContext,
    client: ClientConfig,
    account_key: str,
    export_template: str,
) -> Txn:
    av_name: str | None = None
    av_ledger: str | None = None
    av_ledger_no: str | None = None
    fee_key = client.accounts[account_key].management_fee_ledger_account_key
    if "MANAGEMENT FEE" in description.upper() and fee_key:
        usd = client.export_context(fee_key)
        av_name = usd.account_display_name
        av_ledger = usd.ledger_account_name
        av_ledger_no = usd.ledger_account_number
    return Txn(
        date=txn_date,
        type=txn_type,
        description=description,
        security_ref=None,
        quantity=Decimal("0"),
        price=Decimal("0"),
        amount=abs(amount),
        currency="USD",
        route=export_template,
        av_account_name=av_name,
        av_ledger_account_name=av_ledger,
        av_ledger_account_number=av_ledger_no,
        source_ref=SourceRef(page=page, line_index=line_index, snippet=snippet[:240]),
    )


def _unitized_sweep_detail_enabled(acct: ClientAccount) -> bool:
    cfg = acct.unitized_sweep
    return bool(cfg and cfg.parse_statement_detail)


def _opening_contribution_date(rule: str, period_start: Date) -> Date:
    if rule == "prior_period_end":
        return period_start - timedelta(days=1)
    return period_start


_FDIC_BC_INTEREST_NOTES = (
    "FDIC ELIGIBLE BANK\nDEPOSITS INTEREST\nRECEIVED\n"
    "INSURED DEPOSITS INTEREST CREDITED"
)
_FDIC_HE_REINVEST_NOTES = (
    "FDIC INSURED BANK\nDEPOSITS INTEREST\nREINVESTED\n"
    "INSURED DEPOSITS INTEREST REINVESTED"
)


def _fdic_interest_export_dates(
    *,
    period_start: Date,
    credit_activity_date: Date,
    reinvest_activity_date: Date | None,
    rules: FdicInterestDateRules,
) -> tuple[Date, Date]:
    bc_date = period_start if rules.cash_interest_bc == "period_start" else credit_activity_date
    reinvest_anchor = reinvest_activity_date or credit_activity_date
    he_date = (
        period_start if rules.interest_reinvest_he == "period_start" else reinvest_anchor
    )
    return bc_date, he_date


def _fdic_interest_dates_for_period(
    *,
    sweep_cfg: UnitizedSweepConfig,
    period_start: Date,
    period_end: Date,
    credit_activity_date: Date,
    reinvest_activity_date: Date | None,
) -> tuple[Date, Date]:
    for override in sweep_cfg.interest_date_overrides:
        if (
            override.statement_period_start == period_start
            and override.statement_period_end == period_end
        ):
            return override.bc_date, override.he_date
    return _fdic_interest_export_dates(
        period_start=period_start,
        credit_activity_date=credit_activity_date,
        reinvest_activity_date=reinvest_activity_date,
        rules=sweep_cfg.fdic_interest_dates,
    )


def _main_activity_fdic_line_date(
    pages: list[str],
    notional: Decimal,
    *,
    keyword: str,
) -> Date | None:
    """Process date from summary FDIC activity (first date on matching line)."""
    amt_text = f"{notional:.2f}"
    kw = keyword.upper()
    for blob in pages:
        for raw in blob.splitlines():
            line = _norm(raw)
            upper = line.upper()
            if "FDIC" not in upper or kw not in upper:
                continue
            if amt_text not in line and str(notional) not in line:
                continue
            m = re.match(r"(\d{1,2}/\d{1,2}/\d{2,4})\s+(\d{1,2}/\d{1,2}/\d{2,4})", line)
            if m:
                return _parse_pershing_date(m.group(1))
            m = re.match(r"(\d{1,2}/\d{1,2}/\d{2,4})", line)
            if m:
                return _parse_pershing_date(m.group(1))
    return None


def _main_activity_fdic_credit_date(pages: list[str], notional: Decimal) -> Date | None:
    return _main_activity_fdic_line_date(
        pages, notional, keyword="INTEREST CREDITED"
    )


def _main_activity_fdic_reinvest_date(pages: list[str], notional: Decimal) -> Date | None:
    return _main_activity_fdic_line_date(
        pages, notional, keyword="REINVESTED"
    )


def _body_matches_security(
    body: str, sec: SecurityRef, *, ocr_ticker: str = ""
) -> bool:
    upper = body.upper()
    tick = (sec.ticker or sec.symbol or "").upper()
    standalone = (ocr_ticker or "").strip().upper()
    if tick and standalone and tick == standalone:
        return True
    if tick and re.search(rf"\b{re.escape(tick)}\b", upper):
        return True
    if tick and len(tick) >= 3:
        for word in re.findall(r"[A-Z][A-Z0-9-]+", upper):
            if len(word) > len(tick) and word.startswith(tick):
                return True
    name = (sec.name or "").upper()
    if not name:
        return True
    for raw in re.split(r"[^A-Z0-9]+", name):
        if len(raw) >= 4 and raw in upper:
            return True
    return False


def _amount_in_text(amount: Decimal, text: str) -> bool:
    pieces = (
        f"{amount:.2f}",
        str(amount),
        f"{float(amount):,.2f}",
        f"{float(amount):,.2f}".replace(".00", ""),
    )
    for p in pieces:
        if p and p in text:
            return True
    return False


def _dividend_pay_date_from_window(text: str) -> Date | None:
    if m := re.search(r"\bPD\s+(\d{1,2}/\d{1,2}/\d{2,4})\b", text, re.I):
        return _parse_pershing_date(m.group(1))
    return None


def _last_weekday_on_or_before(d: Date) -> Date:
    from statement_pipeline.golden.dates import last_weekday_on_or_before

    return last_weekday_on_or_before(d)


_DIVIDEND_SKIP_PERIOD_END_WINDOW_RE = re.compile(
    r"(?:^|\n)\s*\d{1,2}/\d{1,2}/\d{1,2}\s+CASH\s+DIVIDEND\s+RECEIVED",
    re.IGNORECASE,
)
_DIVIDEND_LEAD_CASH_PROCESS_RE = re.compile(
    r"(?:^|\n)\s*(\d{1,2}/\d{1,2}/\d{1,2})\s+CASH\s+DIVIDEND\s+RECEIVED",
    re.IGNORECASE,
)


def _dividend_process_date(
    *,
    description: str,
    pages: list[str],
    amount: Decimal,
    ticker: str,
    fallback: Date,
) -> Date:
    """Process date: leading statement line date on CASH DIVIDEND RECEIVED, else activity scan."""
    if m := _DIVIDEND_LEAD_CASH_PROCESS_RE.search(description):
        return _parse_pershing_date(m.group(1))
    main = _main_activity_dividend_process_date(pages, amount=amount, ticker=ticker)
    return main or fallback


def _resolve_dividend_txn_date(
    *,
    account: ClientAccount,
    period_end: Date,
    process: Date,
    pay: Date | None,
    description: str = "",
) -> Date:
    rules = account.de_transaction_date
    if rules is None:
        return process
    txn_date = pay if rules.dividend == "pay_date" and pay is not None else process
    window = rules.dividend_period_end_window_business_days
    if (
        window > 0
        and period_end is not None
        and not _DIVIDEND_SKIP_PERIOD_END_WINDOW_RE.search(description)
    ):
        from statement_pipeline.golden.dates import business_days_apart

        if business_days_apart(txn_date, period_end) <= window:
            txn_date = _last_weekday_on_or_before(period_end - timedelta(days=1))
    return txn_date


def _main_activity_dividend_process_date(
    pages: list[str],
    *,
    amount: Decimal,
    ticker: str,
) -> Date | None:
    """Process date from the main activity dividend block (not PD / stitch back-scan)."""
    tick = ticker.upper()
    for blob in pages:
        if not _amount_in_text(amount, blob):
            continue
        lines = blob.splitlines()
        for i, raw in enumerate(lines):
            norm = _norm(raw)
            if not _amount_in_text(amount, norm):
                continue
            window = "\n".join(lines[max(0, i - 8) : min(len(lines), i + 5)]).upper()
            if "DIVIDEND" not in window:
                continue
            if tick not in window and tick not in norm.upper():
                continue
            for back in lines[max(0, i - 8) : i + 1]:
                stripped = back.strip()
                if dm := re.match(r"^(\d{1,2}/\d{1,2}/\d{2,4})$", stripped):
                    return _parse_pershing_date(dm.group(1))
                bm = re.match(
                    r"^(\d{1,2}/\d{1,2}/\d{2,4})\s+.*DIVIDEND",
                    _norm(back),
                    re.I,
                )
                if bm:
                    return _parse_pershing_date(bm.group(1))
    return None


def _dividend_pay_date_from_context(lines: list[str], idx: int) -> Date | None:
    blob = "\n".join(lines[max(0, idx - 6) : idx + 4])
    if m := re.search(
        r"(\d{1,2}/\d{1,2}/\d{2,4})\s+.*?CASH\s+DIVIDEND\s+RECEIVED",
        blob,
        re.I | re.DOTALL,
    ):
        return _parse_pershing_date(m.group(1))
    if m := re.search(r"\bPD\s+(\d{1,2}/\d{1,2}/\d{2,4})\b", blob, re.I):
        return _parse_pershing_date(m.group(1))
    if m := re.search(r"CASH DIVIDEND RECEIVED\s+(\d{1,2}/\d{1,2}/\d{2,4})", blob, re.I):
        return _parse_pershing_date(m.group(1))
    for back in lines[max(0, idx - 8) : idx]:
        if dm := re.match(r"(\d{1,2}/\d{1,2}/\d{1,2})", back.strip()):
            return _parse_pershing_date(dm.group(1))
    return None


def _security_from_holdings_text(
    body: str, statement_refs: dict[str, SecurityRef]
) -> SecurityRef | None:
    upper = body.upper()
    best: SecurityRef | None = None
    best_len = 0
    for tick, ref in statement_refs.items():
        name = (ref.name or "").upper()
        if len(name) >= 10 and name[:20] in upper and len(name) > best_len:
            best = ref
            best_len = len(name)
        if tick and len(tick) >= 2 and tick.upper() in upper.split():
            if len(tick) > best_len:
                best = ref
                best_len = len(tick)
    return best


def _cash_summary_open_close(pages: list[str]) -> tuple[Decimal | None, Decimal | None]:
    """Opening/closing from Pershing portfolio cash summary (typical brokerage layouts)."""
    valid_pairs: list[tuple[Decimal, Decimal]] = []
    for blob in pages:
        for m in _TOTAL_CASH_DOLLAR_RE.finditer(blob):
            o, c = _money(m.group(1)), _money(m.group(2))
            if o < Decimal("100") and c < Decimal("100"):
                continue
            if o > Decimal("10000") and c < o * Decimal("0.02"):
                continue
            valid_pairs.append((o, c))
    if valid_pairs:
        return max(valid_pairs, key=lambda p: max(p[0], p[1]))
    for blob in pages:
        if m := _CASH_SUMMARY_PAIR_RE.search(blob):
            return _money(m.group(1)), _money(m.group(2))
    big: list[Decimal] = []
    label_re = re.compile(_CASH_DEPOSITS_LABEL, re.IGNORECASE)
    for blob in pages:
        for line in blob.splitlines():
            if not label_re.search(line):
                continue
            for m in re.finditer(r"([\d,]+\.\d{2})", line):
                val = _money(m.group(1))
                if val >= Decimal("1000"):
                    big.append(val)
    if len(big) >= 2:
        return big[0], big[-1]
    if len(big) == 1:
        return None, big[0]
    return None, None


def _sweep_subtotal_open_close(pages: list[str]) -> tuple[Decimal | None, Decimal | None]:
    sweep_open: Decimal | None = None
    sweep_close: Decimal | None = None
    for blob in pages:
        if m := _SWEEP_BNY_SUBTOTAL_RE.search(blob):
            sweep_open = _money(m.group(1))
            sweep_close = _money(m.group(2))
            break
        if m := _SWEEP_DREYFUS_SUBTOTAL_RE.search(blob):
            sweep_open = _money(m.group(1))
            sweep_close = _money(m.group(2))
            break
    return sweep_open, sweep_close


_MGMT_FEE_ACTIVITY_RE = re.compile(
    r"MANAGEMENT\s+FEE.*?\s(-?[\d,]+\.\d{2})",
    re.IGNORECASE | re.DOTALL,
)


def _statement_bc_ledger_activity_net_from_pages(pages: list[str]) -> Decimal:
    net = Decimal("0")
    blob = "\n".join(pages)
    for m in _MGMT_FEE_ACTIVITY_RE.finditer(blob):
        net += Decimal(m.group(1).replace(",", ""))
    seen_paper: set[str] = set()
    for m in _OCR_PAPER_SUBSCRIPTION_RE.finditer(blob):
        sub_id = m.group(2).strip()
        if sub_id in seen_paper:
            continue
        seen_paper.add(sub_id)
        net += _money_ocr(m.group(3))
    return net


_DREYFUS_MMF_INCOME_RE = re.compile(
    r"[\d,]+\.\d{2}\s+[\d,]+\.\d{2}\s+[\d,]+\.\d{2}\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})%",
)


def _dreyfus_mmf_statement_income(pages: list[str]) -> Decimal | None:
    """MMF income from Income and Expense Summary; fallback to sweep detail row."""
    for blob in pages:
        if "Income and Expense Summary" not in blob:
            continue
        if m := _MMF_INCOME_SUMMARY_RE.search(blob):
            return _money(m.group(1))
    for blob in pages:
        if "DREYFUS" not in blob.upper():
            continue
        if m := _DREYFUS_MMF_INCOME_RE.search(blob):
            return _money(m.group(1))
    return None


def _dreyfus_mmf_market_value_open_close(
    pages: list[str],
) -> tuple[Decimal | None, Decimal | None]:
    """Opening/closing market value from Pershing money market fund detail section."""
    mmf_open: Decimal | None = None
    mmf_close: Decimal | None = None
    for blob in pages:
        upper = blob.upper()
        if "DREYFUS" not in upper:
            continue
        if m := _MMF_OPENING_BALANCE_AMOUNT_RE.search(blob):
            mmf_open = _money(m.group(1))
        closes = [_money(m.group(1)) for m in _MMF_CLOSING_BALANCE_AMOUNT_RE.finditer(blob)]
        if closes:
            mmf_close = closes[-1]
    if mmf_open is not None and mmf_close is not None:
        if mmf_close > mmf_open * Decimal("1000"):
            mmf_close = None
    return mmf_open, mmf_close


def _de_avg_buy_posting_date(
    *,
    settlement_dt: Date,
    trade_dt: Date,
    description: str,
    side: str,
) -> Date | None:
    """Golden DE posting date for avg-unit buys when process and trade dates differ."""
    if side != "PURCHASED" or not _is_average_unit_trade(description):
        return None
    gap = abs((settlement_dt - trade_dt).days)
    if gap <= 0:
        return None
    if gap > 2:
        return min(settlement_dt, trade_dt)
    if gap == 1:
        if settlement_dt.month == 2:
            return max(settlement_dt, trade_dt)
        return min(settlement_dt, trade_dt)
    return None


def _de_trade_txn_date(
    *,
    account: ClientAccount,
    side: str,
    description: str,
    trade_dt: Date,
    settlement_dt: Date,
    trade_ccy: str,
) -> Date:
    rules = account.de_transaction_date
    avg = _is_average_unit_trade(description)
    if rules is None:
        if side == "PURCHASED":
            return trade_dt
        if trade_ccy != "USD":
            return trade_dt
        if avg:
            return trade_dt
        return settlement_dt
    if side == "PURCHASED":
        key = rules.buy_average_unit_price if avg else rules.buy
        return settlement_dt if key == "process_settlement_date" else trade_dt
    if trade_ccy != "USD":
        return trade_dt
    if avg:
        key = rules.sell_usd_average_unit_price
    else:
        key = rules.sell_usd
    return settlement_dt if key == "process_settlement_date" else trade_dt


def _money_market_security(
    acct: ClientAccount,
    *,
    secmaster: AvSecurityMaster | None,
    overlay: dict[str, LookupOverlayRow],
    statement_hint: str,
    snapshot_names: SnapshotFundNameIndex | None = None,
) -> tuple[SecurityRef | None, ExtractionIssue | None]:
    mm = acct.money_market_fund
    if mm is None:
        return None, None
    resolved = resolve_unitized_fund_export_name(
        secmaster,
        overlay,
        acct=acct,
        statement_hint=statement_hint,
        snapshot_names=snapshot_names,
    )
    if not resolved.name and not (mm.isin or mm.symbol):
        return None, None
    issue = None
    if resolved.unresolved:
        issue = ExtractionIssue(
            code="unresolved_fund_av_name",
            message=(
                f"no AV SecMaster name for unitized fund ({resolved.note}): "
                f"{statement_hint[:80]}"
            ),
            source_ref=SourceRef(page=1, snippet=statement_hint[:200]),
        )
    return (
        SecurityRef(
            name=resolved.name,
            cusip=mm.cusip,
            isin=mm.isin,
            ticker=mm.symbol,
            symbol=mm.symbol,
        ),
        issue,
    )


def _sweep_detail_export(
    *,
    mode: str,
    acct: ClientAccount,
    reinvest: bool = False,
) -> tuple[str, str]:
    if mode == "mmf":
        if mmf_detail_export_route(acct) == "he":
            return "av_unitized_fund", "sweep_movement"
        if reinvest:
            return "av_mutualfund_txn", "money_market_dividend_reinvest"
        return "av_mutualfund_txn", "money_market_fund"
    return "av_unitized_fund", "bank_sweep"


def _sweep_movement_txn_type(description: str, amount: Decimal) -> TxnType:
    upper = description.upper()
    if "WITHDRAWAL" in upper or "REDEMPTION" in upper:
        return TxnType.WITHDRAWAL
    if any(x in upper for x in ("DEPOSIT", "PURCHASE", "REINVEST")):
        return TxnType.DEPOSIT
    return TxnType.WITHDRAWAL if amount < 0 else TxnType.DEPOSIT


def _parse_sweep_product_detail(
    pages: list[str],
    *,
    client: ClientConfig,
    account_key: str,
    period_start: Date,
    period_end: Date,
    export_context: AVExportContext,
    secmaster: AvSecurityMaster | None = None,
    overlay: dict[str, LookupOverlayRow] | None = None,
    snapshot_names: SnapshotFundNameIndex | None = None,
) -> list[Txn]:
    overlay = overlay or {}
    acct = client.accounts[account_key]
    sweep_cfg = acct.unitized_sweep
    if not sweep_cfg or not sweep_cfg.parse_statement_detail:
        return []

    mode: str | None = None
    txns: list[Txn] = []
    opening_amount: Decimal | None = None
    opening_sweep_mode: str | None = None

    for page_no, blob in enumerate(pages, start=1):
        for line_index, raw in enumerate(blob.splitlines(), start=1):
            s = _norm(raw)
            if "Money Market Fund Detail" in s:
                mode = "mmf"
                continue
            if s == "FDIC Eligible Bank Deposits" or s.startswith("Sweep FDIC Eligible"):
                mode = "fdic"
                continue
            if mode is None:
                continue
            if s.startswith("Total FDIC Eligible Bank Deposits"):
                mode = None
                continue
            if mode == "mmf" and s.startswith("Total ") and "Money" in s:
                mode = None
                continue

            if m := SWEEP_OPENING_BALANCE_RE.match(s):
                opening_amount = abs(_money(m.group(2)))
                opening_sweep_mode = mode
                continue

            m = SWEEP_DETAIL_ACTIVITY_RE.match(s)
            if not m:
                continue

            txn_date = _parse_pershing_date(m.group(1))
            verb = m.group(2)
            desc = m.group(3)
            amount_raw = m.group(4)
            notional = abs(_money(amount_raw))
            desc_upper = desc.upper()
            snippet = s[:240]

            if "INTEREST CREDITED" in desc_upper:
                credit_dt = _main_activity_fdic_credit_date(pages, notional) or txn_date
                reinvest_dt = _main_activity_fdic_reinvest_date(pages, notional)
                bc_date, he_date = _fdic_interest_dates_for_period(
                    sweep_cfg=sweep_cfg,
                    period_start=period_start,
                    period_end=period_end,
                    credit_activity_date=credit_dt,
                    reinvest_activity_date=reinvest_dt,
                )
                txns.append(
                    _unitized_sweep_txn(
                        txn_date=he_date,
                        amount=notional,
                        description=_FDIC_HE_REINVEST_NOTES,
                        txn_type=TxnType.DEPOSIT,
                        page=page_no,
                        line_index=line_index,
                        snippet=snippet,
                        activity_class="sweep_interest_reinvest",
                        export_template="av_unitized_fund",
                        client=client,
                        account_key=account_key,
                        secmaster=secmaster,
                        overlay=overlay,
                        snapshot_names=snapshot_names,
                    )
                )
                if mode == "fdic":
                    txns.append(
                        _bank_cash_txn(
                            txn_date=bc_date,
                            amount=notional,
                            description=_FDIC_BC_INTEREST_NOTES,
                            txn_type=TxnType.DEPOSIT,
                            page=page_no,
                            line_index=line_index,
                            snippet=snippet,
                            export_context=export_context,
                            client=client,
                            account_key=account_key,
                            export_template="av_bank_cash_ledger",
                        ).model_copy(update={"activity_class": "interest_income"})
                    )
                continue

            if verb == "Deposit" and "INCOME REINVEST" in desc_upper:
                export_template, activity_class = _sweep_detail_export(
                    mode=mode or "fdic",
                    acct=acct,
                    reinvest=True,
                )
                if mode == "mmf" and export_template == "av_mutualfund_txn":
                    txns.append(
                        _unitized_sweep_txn(
                            txn_date=txn_date,
                            amount=notional,
                            description=s,
                            txn_type=TxnType.DEPOSIT,
                            page=page_no,
                            line_index=line_index,
                            snippet=snippet,
                            activity_class=activity_class,
                            export_template=export_template,
                            client=client,
                            account_key=account_key,
                            secmaster=secmaster,
                            overlay=overlay,
                            snapshot_names=snapshot_names,
                        )
                    )
                else:
                    txns.append(
                        _unitized_sweep_txn(
                            txn_date=txn_date,
                            amount=notional,
                            description=s,
                            txn_type=TxnType.DEPOSIT,
                            page=page_no,
                            line_index=line_index,
                            snippet=snippet,
                            activity_class="sweep_movement",
                            export_template="av_unitized_fund",
                            client=client,
                            account_key=account_key,
                            secmaster=secmaster,
                            overlay=overlay,
                            snapshot_names=snapshot_names,
                        )
                    )
                    txns.append(
                        _unitized_sweep_txn(
                            txn_date=txn_date,
                            amount=notional,
                            description=f"{s} (income)",
                            txn_type=TxnType.INTEREST,
                            page=page_no,
                            line_index=line_index,
                            snippet=snippet,
                            activity_class="sweep_fund_income",
                            export_template="av_unitized_fund",
                            client=client,
                            account_key=account_key,
                            secmaster=secmaster,
                            overlay=overlay,
                            snapshot_names=snapshot_names,
                        )
                    )
                continue

            txn_type = (
                TxnType.WITHDRAWAL if verb == "Withdrawal" else TxnType.DEPOSIT
            )
            if mode == "mmf":
                export_template, activity_class = _sweep_detail_export(
                    mode="mmf",
                    acct=acct,
                )
            else:
                export_template, activity_class = (
                    "av_unitized_fund",
                    "bank_sweep",
                )
            txns.append(
                _unitized_sweep_txn(
                    txn_date=txn_date,
                    amount=notional,
                    description=s,
                    txn_type=txn_type,
                    page=page_no,
                    line_index=line_index,
                    snippet=snippet,
                    activity_class=activity_class,
                    export_template=export_template,
                    client=client,
                    account_key=account_key,
                    secmaster=secmaster,
                    overlay=overlay,
                    snapshot_names=snapshot_names,
                )
            )

    ob_cfg = sweep_cfg.opening_balance
    emit_opening = period_start.month == 1 and period_start.day == 1
    if ob_cfg.enabled and emit_opening and opening_amount is not None and opening_amount > 0:
        ob_date = _opening_contribution_date(ob_cfg.contribution_date_rule, period_start)
        opening_export, opening_activity = _sweep_detail_export(
            mode=opening_sweep_mode or "fdic",
            acct=acct,
        )
        if opening_activity == "sweep_movement" and opening_sweep_mode == "mmf":
            opening_activity = "sweep_opening_balance"
        elif opening_activity == "bank_sweep":
            opening_activity = "sweep_opening_balance"
            opening_export = "av_unitized_fund"
        txns.insert(
            0,
            _unitized_sweep_txn(
                txn_date=ob_date,
                amount=opening_amount,
                description="Sweep opening balance (statement detail)",
                txn_type=TxnType.DEPOSIT,
                page=1,
                line_index=1,
                snippet="Opening Balance",
                activity_class=opening_activity,
                export_template=opening_export,
                client=client,
                account_key=account_key,
                secmaster=secmaster,
                overlay=overlay,
                snapshot_names=snapshot_names,
            ),
        )

    return txns


def _unitized_sweep_txn(
    *,
    txn_date: Date,
    amount: Decimal,
    description: str,
    txn_type: TxnType,
    page: int,
    line_index: int,
    snippet: str,
    activity_class: str,
    export_template: str,
    client: ClientConfig,
    account_key: str,
    secmaster: AvSecurityMaster | None = None,
    overlay: dict[str, LookupOverlayRow] | None = None,
    snapshot_names: SnapshotFundNameIndex | None = None,
) -> Txn:
    overlay = overlay or {}
    acct = client.accounts[account_key]
    statement_hint = description or snippet
    resolved = resolve_unitized_fund_export_name(
        secmaster,
        overlay,
        acct=acct,
        statement_hint=statement_hint,
        snapshot_names=snapshot_names,
    )
    fund_name = resolved.name
    fund_house = resolved.fund_house
    notional = abs(amount)
    security_ref = None
    if export_template == "av_mutualfund_txn":
        security_ref, _fund_issue = _money_market_security(
            acct,
            secmaster=secmaster,
            overlay=overlay,
            statement_hint=statement_hint,
            snapshot_names=snapshot_names,
        )
    return Txn(
        date=txn_date,
        type=txn_type,
        description=description,
        security_ref=security_ref,
        quantity=notional,
        price=Decimal("1"),
        amount=notional,
        currency="USD",
        route=export_template,
        activity_class=activity_class,
        av_fund_house=fund_house,
        av_fund_name=fund_name,
        av_fund_name_source=resolved.source or None,
        source_ref=SourceRef(page=page, line_index=line_index, snippet=snippet[:240]),
    )


def _parse_activity(
    lines: list[tuple[int, int, str]],
    *,
    pages: list[str],
    period_end: Date,
    statement_refs: dict[str, SecurityRef],
    secmaster: AvSecurityMaster | None,
    overlay: dict[str, LookupOverlayRow] | None,
    export_context: AVExportContext,
    client: ClientConfig,
    account_key: str,
    router: ActivityRouter,
    pages_blob: str = "",
    snapshot_names: SnapshotFundNameIndex | None = None,
    snapshot_symbols: SnapshotSymbolIndex | None = None,
) -> tuple[list[Txn], list[ExtractionIssue]]:
    overlay = overlay or {}
    txns: list[Txn] = []
    issues: list[ExtractionIssue] = []
    idx = 0
    while idx < len(lines):
        page_no, line_index, line = lines[idx]
        if m := _match_trade(line):
            # Activity line columns: process/settlement, then trade.
            settlement_dt = _parse_pershing_date(m.group(1))
            trade_dt = _parse_pershing_date(m.group(2))
            side = m.group(3)
            description = m.group(4)
            qty = _money(m.group(5))
            price = _money(m.group(6))
            amount_local = _money(m.group(7))
            ccy = m.group(8)
            amount = abs(amount_local)
            trade_ccy = ccy
            currency = ccy
            if TRADE_BIC_HEAD_RE.match(_activity_first_line(line)):
                if usd_m := FINAL_USD_IN_BLOCK_RE.search(line):
                    amount = abs(_money(usd_m.group(1)))
                    currency = "USD"
            elif ccy != "USD":
                usd_amt = _foreign_usd_amount_from_block(line)
                if usd_amt is not None:
                    amount = usd_amt
                    currency = "USD"
                else:
                    for j in range(idx + 1, min(idx + 6, len(lines))):
                        _p, _i, nxt = lines[j]
                        if _match_trade(nxt) or CASH_USD_RE.match(_activity_first_line(nxt)):
                            break
                        if bm := BIC_USD_RE.match(nxt):
                            amount = abs(_money(bm.group(2)))
                            currency = "USD"
                            break
                        if tm := FOREIGN_TRADE_USD_TAIL_RE.search(nxt.strip()):
                            amount = abs(_money(tm.group(1)))
                            currency = "USD"
                            break
            fx_pair = f"{trade_ccy} : USD" if trade_ccy != "USD" else "USD : USD"
            final_usd = amount if trade_ccy != "USD" and currency == "USD" else None
            context_isin = _isin_from_text(line, issues)
            ticker = _extract_ticker(description + " " + line)
            src = SourceRef(page=page_no, line_index=line_index, snippet=line[:240])
            sec, issue = _resolve_security(
                secmaster,
                description=description,
                ticker=ticker,
                statement_refs=statement_refs,
                context=line,
            )
            if conflict := _security_statement_conflict(
                block=line, sec=sec, statement_refs=statement_refs
            ):
                issues.append(
                    ExtractionIssue(
                        code="security_conflict",
                        message=conflict,
                        source_ref=src,
                    )
                )
                idx += 1
                continue
            if context_isin and (issue is not None or (sec.isin or "") != context_isin):
                if secmaster and context_isin in secmaster.idx_i:
                    rec = _pick_av_record(secmaster, context_isin, description)
                    sec = SecurityRef(
                        name=description[:120],
                        isin=context_isin,
                        cusip=rec.cusip or sec.cusip,
                        ticker=None,
                        symbol=None,
                    )
                else:
                    sec = SecurityRef(
                        name=description[:120],
                        isin=context_isin,
                        cusip=sec.cusip,
                        ticker=sec.ticker,
                        symbol=sec.symbol,
                    )
                issue = None
            if issue is not None:
                issues.append(issue.model_copy(update={"source_ref": src}))
                idx += 1
                continue
            sec, sym_issues = _finalize_de_security_ref(
                sec,
                description=description,
                block=line,
                secmaster=secmaster,
                snapshot_symbols=snapshot_symbols,
                source_ref=src,
            )
            issues.extend(sym_issues)
            if trade_ccy != "USD" and currency == trade_ccy:
                isin_key = str(sec.isin or context_isin or "")
                usd_amt = _foreign_usd_amount_from_block(line)
                if usd_amt is None and isin_key and pages_blob:
                    usd_amt = _usd_settlement_near_trade(
                        pages_blob,
                        isin=isin_key,
                        description=description,
                        quantity=abs(qty),
                    )
                if usd_amt is not None:
                    amount = usd_amt
                    currency = "USD"
            if "BIC CODE" in line.upper() and trade_ccy != "USD" and currency != "USD":
                idx += 1
                continue
            if _is_fx_rollup_trade(description, trade_ccy=trade_ccy, settled_ccy=ccy):
                idx += 1
                continue
            txn_type = TxnType.BUY if side == "PURCHASED" else TxnType.SELL
            acct_cfg = client.accounts[account_key]
            if trade_ccy != "USD":
                txn_date = trade_dt
            else:
                txn_date = _de_trade_txn_date(
                    account=acct_cfg,
                    side=side,
                    description=f"{description}\n{line}",
                    trade_dt=trade_dt,
                    settlement_dt=settlement_dt,
                    trade_ccy=trade_ccy,
                )
                # Optional de_transaction_date: statement column tie-breaks for avg-unit buys.
                if acct_cfg.de_transaction_date is not None:
                    posting = _de_avg_buy_posting_date(
                        settlement_dt=settlement_dt,
                        trade_dt=trade_dt,
                        description=f"{description}\n{line}",
                        side=side,
                    )
                    if posting is not None:
                        txn_date = posting
            exchange = "OOTC" if sec.isin and not str(sec.isin).startswith("US") else "NYSE"
            activity_class = router.classify_trade()
            txns.append(
                Txn(
                    date=txn_date,
                    settle_date=settlement_dt,
                        type=txn_type,
                        description=description,
                        security_ref=sec,
                        quantity=abs(qty),
                        price=abs(price),
                        amount=amount,
                        currency=currency,
                        exchange=exchange,
                        final_transaction_amount=final_usd,
                        av_currency_pair=fx_pair,
                        route=router.export_route(activity_class),
                        activity_class=activity_class,
                        source_ref=SourceRef(
                            page=page_no, line_index=line_index, snippet=line[:240]
                        ),
                )
            )
            idx += 1
            continue

        first_activity = line.split("\n", 1)[0]

        def _emit_ocr_dividend(
            ocr_div: tuple[Date, str, Decimal],
            *,
            src_line: str,
            src_page: int,
            src_li: int,
        ) -> None:
            txn_date, body, amount = ocr_div
            ticker = _extract_ticker(body + " " + src_line)
            src = SourceRef(page=src_page, line_index=src_li, snippet=src_line[:240])
            div_hint = _dividend_trailing_symbol(src_line)
            sym_pick = _dividend_snapshot_symbol(div_hint=div_hint, ticker=ticker, block=src_line)
            hint_corrected = _dividend_hint_was_corrected(
                div_hint=div_hint, ticker=ticker, block=src_line
            )
            primed = _security_from_snapshot_symbol_hint(
                symbol=sym_pick,
                description=body,
                secmaster=secmaster,
                snapshot_symbols=snapshot_symbols,
            )
            resolved, issue = _resolve_security(
                secmaster,
                description=body,
                ticker=ticker,
                statement_refs=statement_refs,
                context=src_line,
            )
            if issue is not None:
                issues.append(issue.model_copy(update={"source_ref": src}))
                return
            sec = _reconcile_dividend_security(
                primed, resolved, hint_corrected=hint_corrected
            )
            sec, sym_issues = _finalize_de_security_ref(
                sec,
                description=body,
                block=src_line,
                secmaster=secmaster,
                snapshot_symbols=snapshot_symbols,
                source_ref=src,
            )
            issues.extend(sym_issues)
            exchange = "OOTC" if sec.isin and not str(sec.isin).startswith("US") else "NYSE"
            activity_class = router.classify_dividend(body)
            txns.append(
                Txn(
                    date=txn_date,
                    type=TxnType.DIVIDEND,
                    description=body,
                    security_ref=sec,
                    quantity=Decimal("0"),
                    price=Decimal("0"),
                    amount=amount,
                    currency="USD",
                    exchange=exchange,
                    av_currency_pair="USD : USD",
                    route=router.export_route(activity_class),
                    activity_class=activity_class,
                    source_ref=SourceRef(
                        page=src_page, line_index=src_li, snippet=src_line[:240]
                    ),
                )
            )

        ocr_dividends = [
            div
            for segment in line.split("\n")
            if (div := _try_parse_dividend_ocr(segment)) is not None
        ]
        if not ocr_dividends and (div := _try_parse_dividend_ocr(line)) is not None:
            ocr_dividends = [div]
        if ocr_dividends and _match_trade(line) is None:
            for div in ocr_dividends:
                _emit_ocr_dividend(div, src_line=line, src_page=page_no, src_li=line_index)
            idx += 1
            continue

        if client.accounts[account_key].ocr_foreign_tax_cash_activity and (
            ft := FOREIGN_TAX_ACTIVITY_RE.match(_normalize_ocr_line(first_activity))
        ):
            txn_date = _parse_pershing_date(ft.group(1))
            amount = _money(ft.group(2))
            body = _norm(first_activity)
            activity_class = "cash_transfer"
            export_template = router.export_route(activity_class)
            txn_type = TxnType.WITHDRAWAL if amount < 0 else TxnType.DEPOSIT
            txns.append(
                _bank_cash_txn(
                    txn_date=txn_date,
                    amount=amount,
                    description=body,
                    txn_type=txn_type,
                    page=page_no,
                    line_index=line_index,
                    snippet=line[:240],
                    export_context=export_context,
                    client=client,
                    account_key=account_key,
                    export_template=export_template,
                ).model_copy(update={"activity_class": activity_class})
            )
            idx += 1
            continue

        foreign_div = FOREIGN_DIVIDEND_RE.match(_normalize_ocr_line(first_activity))
        if foreign_div:
            txn_date = _parse_pershing_date(foreign_div.group(1))
            body = foreign_div.group(2)
            amount = _money(foreign_div.group(3))
            ticker = _extract_ticker(body + " " + line)
            src = SourceRef(page=page_no, line_index=line_index, snippet=line[:240])
            div_hint = _dividend_trailing_symbol(line)
            sym_pick = _dividend_snapshot_symbol(div_hint=div_hint, ticker=ticker, block=line)
            hint_corrected = _dividend_hint_was_corrected(
                div_hint=div_hint, ticker=ticker, block=line
            )
            primed = _security_from_snapshot_symbol_hint(
                symbol=sym_pick,
                description=body,
                secmaster=secmaster,
                snapshot_symbols=snapshot_symbols,
            )
            resolved, issue = _resolve_security(
                secmaster,
                description=body,
                ticker=ticker,
                statement_refs=statement_refs,
                context=line,
            )
            if issue is not None:
                issues.append(issue.model_copy(update={"source_ref": src}))
                idx += 1
                continue
            sec = _reconcile_dividend_security(
                primed, resolved, hint_corrected=hint_corrected
            )
            sec, sym_issues = _finalize_de_security_ref(
                sec,
                description=body,
                block=line,
                secmaster=secmaster,
                snapshot_symbols=snapshot_symbols,
                source_ref=src,
            )
            issues.extend(sym_issues)
            exchange = "OOTC" if sec.isin and not str(sec.isin).startswith("US") else "NYSE"
            txns.append(
                Txn(
                    date=txn_date,
                    type=TxnType.DIVIDEND,
                    description=body,
                    security_ref=sec,
                    quantity=Decimal("0"),
                    price=Decimal("0"),
                    amount=amount,
                    currency="USD",
                    exchange=exchange,
                    av_currency_pair="USD : USD",
                    route=router.export_route(router.classify_dividend(body)),
                    activity_class=router.classify_dividend(body),
                    source_ref=src,
                )
            )
            idx += 1
            continue

        div_m = DIVIDEND_SIMPLE_RE.match(line) or DIVIDEND_RE.match(line)
        if div_m:
            if DIVIDEND_SIMPLE_RE.match(line):
                txn_date = _parse_pershing_date(div_m.group(1))
                amount = _money(div_m.group(2))
                body = line
            else:
                txn_date = _parse_pershing_date(div_m.group(1))
                body = div_m.group(3)
                amount = _money(div_m.group(4))
            ticker = _extract_ticker(body + " " + line)
            pay_dt = _dividend_pay_date_from_window(line)
            process_dt = _dividend_process_date(
                description=line,
                pages=pages,
                amount=amount,
                ticker=ticker or "",
                fallback=txn_date,
            )
            acct_cfg = client.accounts[account_key]
            txn_date = _resolve_dividend_txn_date(
                account=acct_cfg,
                period_end=period_end,
                process=process_dt,
                pay=pay_dt,
                description=line,
            )
            src = SourceRef(page=page_no, line_index=line_index, snippet=line[:240])
            div_hint = _dividend_trailing_symbol(line)
            sym_pick = _dividend_snapshot_symbol(div_hint=div_hint, ticker=ticker, block=line)
            hint_corrected = _dividend_hint_was_corrected(
                div_hint=div_hint, ticker=ticker, block=line
            )
            primed = _security_from_snapshot_symbol_hint(
                symbol=sym_pick,
                description=body,
                secmaster=secmaster,
                snapshot_symbols=snapshot_symbols,
            )
            resolved, issue = _resolve_security(
                secmaster,
                description=body,
                ticker=ticker,
                statement_refs=statement_refs,
                context=line,
            )
            if issue is not None:
                issues.append(issue.model_copy(update={"source_ref": src}))
                idx += 1
                continue
            sec = _reconcile_dividend_security(
                primed, resolved, hint_corrected=hint_corrected
            )
            sec, sym_issues = _finalize_de_security_ref(
                sec,
                description=body,
                block=line,
                secmaster=secmaster,
                snapshot_symbols=snapshot_symbols,
                source_ref=src,
            )
            issues.extend(sym_issues)
            exchange = "OOTC" if sec.isin and not str(sec.isin).startswith("US") else "NYSE"
            activity_class = router.classify_dividend(body)
            txns.append(
                Txn(
                    date=txn_date,
                    type=TxnType.DIVIDEND,
                    description=body,
                    security_ref=sec,
                    quantity=Decimal("0"),
                    price=Decimal("0"),
                    amount=amount,
                    currency="USD",
                    exchange=exchange,
                    av_currency_pair="USD : USD",
                    route=router.export_route(activity_class),
                    activity_class=activity_class,
                    source_ref=src,
                )
            )
            idx += 1
            continue

        first_line = line.split("\n", 1)[0]
        if m := CASH_USD_RE.match(first_line):
            txn_date = _parse_pershing_date(m.group(1))
            body = m.group(2)
            if "\n" in line:
                body = f"{body}\n{line.split(chr(10), 1)[1]}"
            amount = _money(m.group(3))
            upper_first = first_line.upper()
            if any(x in upper_first for x in ("GLOBAL CASH", "TOTAL ", "NET CHANGE")):
                idx += 1
                continue
            upper = body.upper()
            if "DIVIDEND" in upper and "FDIC" not in upper:
                if sm := DIVIDEND_SIMPLE_RE.match(first_line):
                    txn_date = _parse_pershing_date(sm.group(1))
                    amount = _money(sm.group(2))
                    body_div = body
                    ticker = _extract_ticker(body_div + " " + line)
                    src = SourceRef(page=page_no, line_index=line_index, snippet=line[:240])
                    sec, issue = _resolve_security(
                        secmaster,
                        description=body_div,
                        ticker=ticker,
                        statement_refs=statement_refs,
                        context=line,
                    )
                    if issue is None:
                        sec, sym_issues = _finalize_de_security_ref(
                            sec,
                            description=body_div,
                            block=line,
                            secmaster=secmaster,
                            snapshot_symbols=snapshot_symbols,
                            source_ref=src,
                        )
                        issues.extend(sym_issues)
                        exchange = (
                            "OOTC" if sec.isin and not str(sec.isin).startswith("US") else "NYSE"
                        )
                        ac = router.classify_dividend(body_div)
                        txns.append(
                            Txn(
                                date=txn_date,
                                type=TxnType.DIVIDEND,
                                description=body_div,
                                security_ref=sec,
                                quantity=Decimal("0"),
                                price=Decimal("0"),
                                amount=amount,
                                currency="USD",
                                exchange=exchange,
                                av_currency_pair="USD : USD",
                                route=router.export_route(ac),
                                activity_class=ac,
                                source_ref=SourceRef(
                                    page=page_no, line_index=line_index, snippet=line[:240]
                                ),
                            )
                        )
                idx += 1
                continue
            activity_class = router.classify_cash_line(body.split("\n", 1)[0])
            acct_cfg = client.accounts[account_key]
            if _unitized_sweep_detail_enabled(acct_cfg) and activity_class in (
                "bank_sweep",
                "sweep_fund_income",
                "sweep_interest_reinvest",
            ):
                idx += 1
                continue
            if _unitized_sweep_detail_enabled(acct_cfg) and activity_class == "interest_income":
                body_upper = body.upper()
                if any(x in body_upper for x in ("FDIC", "INSURED DEP", "BNY INSURED")):
                    idx += 1
                    continue
            export_template = router.export_route(activity_class)
            if not export_template or activity_class == "trade_settlement":
                idx += 1
                continue
            if activity_class == "sweep_fund_income":
                txn_type = TxnType.INTEREST
            elif activity_class == "sweep_interest_reinvest":
                txn_type = TxnType.DEPOSIT
            elif activity_class == "bank_sweep":
                txn_type = _sweep_movement_txn_type(body, amount)
            else:
                txn_type = TxnType.WITHDRAWAL if amount < 0 else TxnType.DEPOSIT
            if export_template == "av_unitized_fund":
                txns.append(
                    _unitized_sweep_txn(
                        txn_date=txn_date,
                        amount=amount,
                        description=body,
                        txn_type=txn_type,
                        page=page_no,
                        line_index=line_index,
                        snippet=line,
                        activity_class=activity_class,
                        export_template=export_template,
                        client=client,
                        account_key=account_key,
                        secmaster=secmaster,
                        overlay=overlay,
                        snapshot_names=snapshot_names,
                    )
                )
            elif router.exports_to_bc_ledger(activity_class):
                txn = _bank_cash_txn(
                    txn_date=txn_date,
                    amount=amount,
                    description=body,
                    txn_type=txn_type,
                    page=page_no,
                    line_index=line_index,
                    snippet=line,
                    export_context=export_context,
                    client=client,
                    account_key=account_key,
                    export_template=export_template,
                )
                if activity_class in ("management_fee", "advisory_fee"):
                    txn = txn.model_copy(
                        update={
                            "activity_class": activity_class,
                            "av_ledger_account_name": txn.av_ledger_account_name
                            or "Management Fees",
                        }
                    )
                else:
                    txn = txn.model_copy(update={"activity_class": activity_class})
                txns.append(txn)
            else:
                txns.append(
                    Txn(
                        date=txn_date,
                        type=txn_type,
                        description=body,
                        security_ref=None,
                        quantity=Decimal("0"),
                        price=Decimal("0"),
                        amount=abs(amount),
                        currency="USD",
                        route=export_template,
                        activity_class=activity_class,
                        source_ref=SourceRef(
                            page=page_no, line_index=line_index, snippet=line[:240]
                        ),
                    )
                )
            idx += 1
            continue

        if BIC_USD_RE.match(line):
            idx += 1
            continue

        idx += 1

    return txns, issues


def _parse_holdings_mv(pages: list[str], period_end: Date) -> tuple[list[Holding], Decimal | None]:
    holdings: list[Holding] = []
    reported: Decimal | None = None
    header = pages[0] if pages else ""
    flat = header.replace("\n", " ")
    if m := END_ACCOUNT_RE.search(flat):
        reported = _money(m.group(1))
    for m in ASSET_CLASS_RE.finditer(flat):
        label, _last, current = m.groups()
        holdings.append(
            Holding(
                security_ref=SecurityRef(name=label),
                quantity=Decimal("1"),
                price=None,
                market_value=_money(current),
                as_of=period_end,
                source_ref=SourceRef(page=1, line_index=1, snippet=label),
            )
        )
    return holdings, reported


def _drop_stitch_dividends_covered_by_main(txns: list[Txn], stitch: list[Txn]) -> list[Txn]:
    covered = {
        (t.security_ref.cusip, t.amount)
        for t in txns
        if t.type == TxnType.DIVIDEND
        and t.security_ref is not None
        and t.security_ref.cusip
    }
    return [
        t
        for t in stitch
        if not (
            t.type == TxnType.DIVIDEND
            and t.security_ref is not None
            and t.security_ref.cusip
            and (t.security_ref.cusip, t.amount) in covered
        )
    ]


def _txn_source_identity(txn: Txn) -> tuple[object, ...]:
    sr = txn.source_ref
    snippet = (sr.snippet or txn.description or "").strip()
    return (sr.page, sr.line_index, snippet, txn.route, txn.type)


def _vertical_ocr_dividend_stitch(txn: Txn) -> bool:
    """OCR vertical dividend recovered from activity layout, not the dated main grid line."""
    sn = (txn.source_ref.snippet or txn.description or "").strip()
    if not re.match(r"^(?:CASH|FOREIGN)", sn, re.IGNORECASE):
        return False
    return bool(
        re.search(
            r"(?:CASH\s+DIVIDEND\s+RECEIVED|FOREIGN\s+SECURITY\s+DIVIDEND)",
            sn,
            re.IGNORECASE,
        )
    )


def _dedupe_txns(
    txns: list[Txn],
    *,
    period_start: Date | None = None,
    period_end: Date | None = None,
) -> list[Txn]:
    trade_keys: dict[tuple[object, ...], Txn] = {}
    other: list[Txn] = []
    for txn in txns:
        if txn.type not in (TxnType.BUY, TxnType.SELL) or txn.security_ref is None:
            other.append(txn)
            continue
        key = (
            txn.date,
            txn.type,
            txn.security_ref.isin,
            txn.quantity,
            txn.route,
        )
        prior = trade_keys.get(key)
        if prior is None:
            trade_keys[key] = txn
            continue
        if prior.currency != "USD" and txn.currency == "USD":
            trade_keys[key] = txn

    deduped_other: list[Txn] = []
    seen_other: set[tuple[object, ...]] = set()
    for txn in other:
        isin = txn.security_ref.isin if txn.security_ref else None
        cusip = txn.security_ref.cusip if txn.security_ref else None
        if txn.type == TxnType.DIVIDEND and txn.route == "av_direct_equity_txn":
            ident = _txn_source_identity(txn)
            if ident in seen_other:
                continue
            seen_other.add(ident)
            deduped_other.append(txn)
            continue
        desc_sig = ""
        if txn.route == "av_bank_cash_ledger":
            desc_sig = (
                txn.description
                if "PAPER SUBSCRIPTION" in txn.description.upper()
                else txn.description[:48]
            )
        other_key = (
            txn.date,
            txn.type,
            txn.amount,
            txn.route,
            isin,
            cusip,
            txn.activity_class,
            desc_sig,
        )
        if other_key in seen_other:
            continue
        seen_other.add(other_key)
        deduped_other.append(txn)
    def _in_statement_period(txn: Txn) -> bool:
        if period_start is None or period_end is None:
            return True
        return period_start <= txn.date <= period_end

    main_div_slots: dict[tuple[str, Decimal], int] = {}
    for t in deduped_other:
        if (
            t.type == TxnType.DIVIDEND
            and t.route == "av_direct_equity_txn"
            and t.security_ref is not None
            and t.security_ref.cusip
            and not _vertical_ocr_dividend_stitch(t)
            and _in_statement_period(t)
        ):
            key = (t.security_ref.cusip, t.amount)
            main_div_slots[key] = main_div_slots.get(key, 0) + 1

    def _drop_vertical_stitch_dup(t: Txn) -> bool:
        if not (
            t.type == TxnType.DIVIDEND
            and t.route == "av_direct_equity_txn"
            and t.security_ref is not None
            and t.security_ref.cusip
            and _vertical_ocr_dividend_stitch(t)
            and _in_statement_period(t)
        ):
            return False
        key = (t.security_ref.cusip, t.amount)
        remaining = main_div_slots.get(key, 0)
        if remaining <= 0:
            return False
        main_div_slots[key] = remaining - 1
        return True

    deduped_other = [t for t in deduped_other if not _drop_vertical_stitch_dup(t)]
    out = list(trade_keys.values()) + deduped_other
    out.sort(key=lambda t: (t.date, t.type.value, str(t.amount)))
    return out


def _account_key_for_token(client: ClientConfig, account_token: str) -> str:
    for key, acct in client.accounts.items():
        if acct.account_suffix and acct.account_suffix in account_token:
            if key.endswith("_usd"):
                continue
            return key
    msg = f"no client account for custodian account '{account_token}'"
    raise ValueError(msg)


def _apply_page_provenance(txns: list[Txn], provenance: list[ExtractedPage]) -> list[Txn]:
    by_page = {p.page_no: p for p in provenance}
    out: list[Txn] = []
    for txn in txns:
        meta = by_page.get(txn.source_ref.page)
        if meta is None or not meta.from_ocr:
            out.append(txn)
            continue
        out.append(
            txn.model_copy(
                update={
                    "source_ref": txn.source_ref.model_copy(
                        update={
                            "from_ocr": True,
                            "ocr_confidence": meta.ocr_confidence,
                        }
                    )
                }
            )
        )
    return out


def extract_pershing_statement(
    path: Path,
    *,
    client: ClientConfig,
    account_key: str | None = None,
) -> Statement:
    provenance = extract_pages(path)
    pages = [p.text for p in provenance]
    if not any(p.strip() for p in pages):
        msg = f"no extractable text in PDF '{path.name}' (OCR unavailable or failed)"
        raise ValueError(msg)

    account_token = ""
    for blob in pages:
        if m := ACCOUNT_RE.search(blob):
            account_token = m.group(1)
            break
    resolved_key = account_key or _account_key_for_token(client, account_token)
    export_context = client.export_context(resolved_key)
    period_start, period_end = _parse_period_dates(pages[0])

    secmaster_base = client.av_secmaster_dir()
    secmaster_as_of = read_av_secmaster_as_of(secmaster_base)
    secmaster = load_client_secmaster(client)
    overlay = client_overlay_index(client)

    router = client.activity_router()
    reset_pershing_identifier_stats()
    snapshot = load_snapshot(client.client_id, client.repo_root())
    set_pershing_identifier_av_lookup(
        IdentifierAvLookup.from_sources(secmaster, snapshot)
    )
    snapshot_symbols = build_snapshot_symbol_index(snapshot)
    statement_refs = _build_holdings_index(pages, snapshot_symbols=snapshot_symbols)
    snapshot_names = build_snapshot_fund_name_index(snapshot)
    activity = _merge_continuations(_activity_lines(pages))
    pages_blob = "\n".join(pages)
    txns, issues = _parse_activity(
        activity,
        pages=pages,
        period_end=period_end,
        statement_refs=statement_refs,
        secmaster=secmaster,
        overlay=overlay,
        export_context=export_context,
        client=client,
        account_key=resolved_key,
        router=router,
        pages_blob=pages_blob,
        snapshot_names=snapshot_names,
        snapshot_symbols=snapshot_symbols,
    )
    detail_txns = _parse_sweep_product_detail(
        pages,
        client=client,
        account_key=resolved_key,
        period_start=period_start,
        period_end=period_end,
        export_context=export_context,
        secmaster=secmaster,
        overlay=overlay,
        snapshot_names=snapshot_names,
    )
    txns = detail_txns + txns
    ocr_pages = sum(1 for p in provenance if p.from_ocr)
    if ocr_pages >= max(3, len(provenance) // 2):
        ocr_extra = _parse_ocr_vertical_activity(
            pages,
            period_end=period_end,
            secmaster=secmaster,
            overlay=overlay,
            statement_refs=statement_refs,
            router=router,
            client=client,
            account_key=resolved_key,
            export_context=export_context,
            snapshot_names=snapshot_names,
        )
        ocr_extra = _drop_stitch_dividends_covered_by_main(txns, ocr_extra)
        txns = _dedupe_txns(
            txns + ocr_extra,
            period_start=period_start,
            period_end=period_end,
        )
    txns = _apply_bny_sweep_verbs_from_statement_layout(txns, pages)
    txns = _apply_page_provenance(txns, provenance)
    holdings, total_mv = _parse_holdings_mv(pages, period_end)

    opening: Decimal | None = None
    for blob in pages:
        if m := BEGIN_ACCOUNT_RE.search(blob):
            opening = _money(m.group(1))
            break

    ending_account: Decimal | None = None
    for blob in pages:
        if ending_account is None and (m := END_ACCOUNT_RE.search(blob)):
            ending_account = _money(m.group(1))
    cash_open, cash_close = _cash_summary_open_close(pages)
    sweep_open, sweep_close = _sweep_subtotal_open_close(pages)
    if (
        cash_open is not None
        and cash_close is not None
        and sweep_open is not None
        and sweep_close is not None
    ):
        # Reject OCR garbage per period-end cash, not max(open,close) vs close only
        # (May-2026: legitimate sweep open can exceed month-end total cash after withdrawals).
        if (
            sweep_open > cash_open * Decimal("1.5")
            or sweep_close > cash_close * Decimal("1.5")
        ):
            sweep_open, sweep_close = None, None

    closing = ending_account if ending_account is not None else total_mv
    txn_type_totals: dict[str, Decimal] = {}
    if cash_open is not None:
        txn_type_totals["cash_summary_opening"] = cash_open
    if cash_close is not None:
        txn_type_totals["cash_summary_closing"] = cash_close
    if sweep_open is not None:
        txn_type_totals["sweep_subtotal_opening"] = sweep_open
    if sweep_close is not None:
        txn_type_totals["sweep_subtotal_closing"] = sweep_close
    acct_cfg = client.accounts[resolved_key]
    txn_type_totals["statement_bc_ledger_activity_net"] = (
        _statement_bc_ledger_activity_net_from_pages(pages)
    )
    if acct_cfg.money_market_fund is not None:
        mmf_open, mmf_close = _dreyfus_mmf_market_value_open_close(pages)
        if mmf_open is not None:
            txn_type_totals["mmf_market_value_opening"] = mmf_open
        if mmf_close is not None:
            txn_type_totals["mmf_market_value_closing"] = mmf_close
        mmf_income = _dreyfus_mmf_statement_income(pages)
        if mmf_income is not None:
            txn_type_totals["mmf_statement_income"] = mmf_income

    for extra_issue in pershing_identifier_stats().extraction_issues:
        if isinstance(extra_issue, ExtractionIssue) and extra_issue not in issues:
            issues.append(extra_issue)

    id_stats = pershing_identifier_stats()
    stmt_row_counts: dict[str, int] = {
        "txns": len(txns),
        "holdings": len(holdings),
    }
    if id_stats.cusip_unverified_suppressed:
        stmt_row_counts["cusip_unverified_suppressed"] = (
            id_stats.cusip_unverified_suppressed
        )

    statement = Statement(
        id=str(uuid.uuid4()),
        source_file=path.name,
        source_sha256=sha256_file(path),
        institution="Pershing",
        account_ref=export_context.account_number_masked,
        export_context=export_context,
        statement_type=StatementType.BROKERAGE,
        period_start=period_start,
        period_end=period_end,
        currency="USD",
        reported_totals=ReportedTotals(
            opening_balance=opening,
            closing_balance=closing,
            total_market_value=total_mv,
            txn_type_totals=txn_type_totals,
            row_counts=stmt_row_counts,
        ),
        pages=StatementPages(txns=txns, holdings=holdings, issues=issues),
        reference_as_of=(
            {"av_secmaster": secmaster_as_of} if secmaster_as_of is not None else {}
        ),
    )
    attach_pending_export_metadata(statement)
    return statement