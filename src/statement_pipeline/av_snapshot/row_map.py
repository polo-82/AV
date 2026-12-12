"""Map template-shaped xlsx rows to AvTransaction."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from statement_pipeline.av_snapshot.models import AvModule, AvTransaction
from statement_pipeline.golden.dates import parse_row_date


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError):
        return None


def _str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _account_suffix(account_number: str | None) -> str:
    if not account_number:
        return ""
    digits = "".join(ch for ch in account_number if ch.isdigit())
    return digits[-4:] if len(digits) >= 4 else account_number


def _row_hash(module: AvModule, payload: dict[str, Any]) -> str:
    body = json.dumps({"module": module.value, **payload}, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _txn_date(row: dict[str, Any], module: AvModule) -> date | None:
    keys = (
        "Transaction Date *",
        "Transaction Date*",
        "TRADE_DATE *",
    )
    for key in keys:
        if key in row:
            return parse_row_date(row.get(key))
    return None


def row_to_av_transaction(
    row: dict[str, Any],
    *,
    module: AvModule,
    source_file: str,
) -> AvTransaction | None:
    txn_date = _txn_date(row, module)
    if txn_date is None:
        return None

    entity: str | None = None
    account_name: str | None = None
    account_number: str | None = None
    security_name: str | None = None
    isin: str | None = None
    cusip: str | None = None
    symbol: str | None = None
    txn_type: str | None = None
    quantity: Decimal | None = None
    price: Decimal | None = None
    amount: Decimal | None = None
    notes: str | None = None
    transaction_id: str | None = None

    if module == AvModule.BC:
        entity = _str(row.get("Entity *"))
        account_name = _str(row.get("Account Name *"))
        account_number = _str(row.get("Account Number *"))
        txn_type = _str(row.get("Type *"))
        amount = _dec(row.get("Amount *"))
        notes = _str(row.get("Notes"))
    elif module == AvModule.DE:
        entity = _str(row.get("Entity name / First holder*"))
        account_number = _str(row.get("DP Client ID No / Custodian Account Number *"))
        security_name = _str(row.get("Stock Name"))
        isin = _str(row.get("ISIN *"))
        cusip = _str(row.get("CUSIP *"))
        symbol = _str(row.get("Symbol"))
        txn_type = _str(row.get("Transaction Type *"))
        quantity = _dec(row.get("Quantity*"))
        price = _dec(row.get("Price*"))
        amount = _dec(row.get("Net Amount"))
        notes = _str(row.get("Notes"))
    elif module == AvModule.HE:
        entity = _str(row.get("Entity Name *"))
        account_name = _str(row.get("Account Name*"))
        account_number = _str(row.get("Account Number *"))
        security_name = _str(row.get("Fund Name *"))
        txn_type = _str(row.get("Transaction Type *"))
        quantity = _dec(row.get("Quantity*"))
        price = _dec(row.get("Price*"))
        amount = _dec(row.get("Amount *"))
        notes = _str(row.get("Notes"))
    elif module == AvModule.MF:
        entity = _str(row.get("INVESTOR_NAME *"))
        account_number = _str(row.get("FOLIO_NUMBER *"))
        security_name = _str(row.get("SCHEME_NAME"))
        isin = _str(row.get("ISIN"))
        txn_type = _str(row.get("TRANSACTION_TYPE *"))
        quantity = _dec(row.get("UNITS *"))
        price = _dec(row.get("PRICE *"))
        amount = _dec(row.get("AMOUNT *"))
    elif module == AvModule.PMS:
        entity = _str(row.get("Entity name *"))
        account_name = _str(row.get("Account Name *"))
        account_number = _str(row.get("Account Number *"))
        security_name = _str(row.get("Fund Name *"))
        txn_type = _str(row.get("Transaction Type *"))
        quantity = _dec(row.get("Quantity*"))
        price = _dec(row.get("Price*"))
        amount = _dec(row.get("Amount *"))
        notes = _str(row.get("Notes"))

    if amount is None:
        # Optional amount cells may be blank. Required amounts and unparseable
        # decimals are rejected by validate_row_cells before import reaches here.
        amount = Decimal("0")

    hash_payload = {
        "account": account_number,
        "type": txn_type,
        "date": txn_date.isoformat(),
        "amount": str(amount),
        "qty": str(quantity) if quantity is not None else None,
        "isin": isin,
        "cusip": cusip,
        "symbol": symbol,
        "security": security_name,
    }
    row_hash = _row_hash(module, hash_payload)

    if account_number:
        _account_suffix(account_number)

    raw: dict[str, object] = {}
    for key, val in row.items():
        if isinstance(val, (datetime, date)):
            raw[key] = val.isoformat()
        elif val is not None:
            raw[key] = val

    return AvTransaction(
        module=module,
        entity=entity,
        account_name=account_name,
        account_number=account_number,
        security_name=security_name,
        isin=isin,
        cusip=cusip,
        symbol=symbol,
        txn_type=txn_type,
        txn_date=txn_date,
        quantity=quantity,
        price=price,
        amount=amount,
        notes=notes,
        transaction_id=transaction_id,
        source_file=source_file,
        row_hash=row_hash,
        raw=raw,
    )


def account_suffix_from_txn(txn: AvTransaction) -> str:
    return _account_suffix(txn.account_number)