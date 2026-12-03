"""Post-import mapping presets for AV templates with canonical model coverage."""

from __future__ import annotations

from pathlib import Path

from statement_pipeline.templates.models import (
    ColumnDef,
    FieldRule,
    LookupOnMiss,
    LookupRule,
    MappingRule,
    TemplateDef,
    TodoRule,
)


def _set_mapping(columns: list[ColumnDef], header: str, rule: MappingRule) -> None:
    target = header.strip()
    for col in columns:
        if col.name == header or col.name.strip() == target:
            col.mapping = rule
            return
    msg = f"column '{header}' not found in template"
    raise KeyError(msg)


def apply_column_presets(defn: TemplateDef, *, source_path: Path) -> TemplateDef:
    del source_path
    sheet = defn.sheets[0]
    cols = sheet.columns

    if defn.id == "av_bank_cash_ledger":
        defn = defn.model_copy(
            update={
                "reference_tables": {
                    "av_bank_txn_type_labels": {
                        "deposit": "Deposit",
                        "withdrawal": "Withdrawal",
                        "interest": "Interest",
                        "fee": "Fee",
                        "transfer_in": "Transfer In",
                        "transfer_out": "Transfer Out",
                        "dividend": "Dividend",
                        "other": "Other",
                    }
                }
            }
        )
        sheet = defn.sheets[0]
        cols = sheet.columns
        _set_mapping(cols, "Transaction Date*", FieldRule(path="txn.date"))
        _set_mapping(cols, "Amount *", FieldRule(path="txn.amount"))
        _set_mapping(cols, "Account Number *", FieldRule(path="statement.account_ref"))
        _set_mapping(
            cols,
            "Type *",
            LookupRule(
                table="av_bank_txn_type_labels",
                key=FieldRule(path="txn.type"),
                on_miss=LookupOnMiss.DEFAULT,
                default="Other",
            ),
        )
        _set_mapping(cols, "Notes", FieldRule(path="txn.description"))
        return defn

    if defn.id == "av_direct_equity_txn":
        defn = defn.model_copy(
            update={
                "reference_tables": {
                    "av_equity_txn_type_labels": {
                        "buy": "Buy",
                        "sell": "Sell",
                        "dividend": "Dividend",
                        "interest": "Interest",
                        "fee": "Fee",
                        "other": "Other",
                    }
                }
            }
        )
        sheet = defn.sheets[0]
        cols = sheet.columns
        _set_mapping(cols, "Transaction Date *", FieldRule(path="txn.date"))
        _set_mapping(cols, "Quantity*", FieldRule(path="txn.quantity"))
        _set_mapping(cols, "Price*", FieldRule(path="txn.price"))
        _set_mapping(cols, "Net Amount", FieldRule(path="txn.amount"))
        _set_mapping(cols, "Symbol", FieldRule(path="txn.security_ref.ticker"))
        _set_mapping(cols, "ISIN *", FieldRule(path="txn.security_ref.isin"))
        _set_mapping(cols, "Scrip Name", FieldRule(path="txn.security_ref.name"))
        _set_mapping(cols, "Currency *", FieldRule(path="txn.currency"))
        _set_mapping(
            cols,
            "Transaction Type *",
            LookupRule(
                table="av_equity_txn_type_labels",
                key=FieldRule(path="txn.type"),
                on_miss=LookupOnMiss.DEFAULT,
                default="Other",
            ),
        )
        return defn

    if defn.id == "av_managed_fund":
        defn = defn.model_copy(
            update={
                "reference_tables": {
                    "av_pe_flow_type_labels": {
                        "commitment": "Commitment",
                        "call": "Capital Call",
                        "distribution": "Distribution",
                        "nav": "NAV",
                    }
                }
            }
        )
        sheet = defn.sheets[0]
        cols = sheet.columns
        _set_mapping(cols, "Transaction Date *", FieldRule(path="fund_flow.date"))
        _set_mapping(cols, "Amount *", FieldRule(path="fund_flow.amount"))
        _set_mapping(cols, "Fund Name *", FieldRule(path="fund_flow.fund_ref"))
        _set_mapping(
            cols,
            "Transaction Type *",
            LookupRule(
                table="av_pe_flow_type_labels",
                key=FieldRule(path="fund_flow.flow_type"),
                on_miss=LookupOnMiss.DEFAULT,
                default="Commitment",
            ),
        )
        return defn

    for col in cols:
        if isinstance(col.mapping, TodoRule):
            continue
    return defn