# MF template mapping

## Routing precedence

Pershing statements may show a **Money Market Fund Detail** block. Export route is decided in `routing.sweep_mmf.mmf_detail_export_route`:

1. If `unitized_sweep.sweep_names` matches the account configured sweep vehicle (`unitized_fund_*`, optional `money_market_fund` ids) → **`he`** (`av_unitized_fund`), including opening balance as **Contribution** and configured sweep activity.
2. Otherwise → **`mf`** (`av_mutualfund_txn`) for non-sweep money market funds.

Example: `clients/generic/config.yaml` → `pershing_acct_b.unitized_sweep.sweep_names` (set in your private client config).

## Column table (`templates/av/av_mutualfund_txn/1.0.0.yaml`)

| Column | Source or rule | Status |
|--------|----------------|--------|
| MF_NAME * | `statement.export_context.account_display_name` | mapped |
| INVESTOR_NAME * | `statement.export_context.entity_name` | mapped |
| Entity ID | `statement.export_context.entity_id` | mapped |
| PAN_NUMBER | `statement.export_context.pan_number` | mapped |
| FOLIO_NUMBER * | `statement.export_context.account_number_masked` | mapped |
| CURRENCY * | `txn.currency` | mapped |
| PRODUCT_CODE | const blank | mapped |
| ISIN | `txn.security_ref.isin` (client `money_market_fund` config) | mapped |
| SYMBOL | `txn.security_ref.symbol` | mapped |
| CUSIP | `txn.security_ref.cusip` | mapped |
| SCHEME_NAME | `txn.security_ref.name` | mapped |
| TRADE_DATE * | `txn.date` | mapped |
| TRANSACTION_TYPE * | reinvest → Dividend Reinvestment; withdrawal → Redemption; else Purchase | mapped |
| DIVIDEND_RATE * | const `0` (unless payout rows require `1`) | mapped |
| AMOUNT * | `txn.amount` | mapped |
| UNITS * | `txn.quantity` | mapped |
| PRICE * | `txn.price` | mapped |
| Notes | `txn.description` | mapped |

Columns omitted on upload (AV fills post-import): Position ID, Lot ID, audit timestamps.

## Open questions

1. Third-party fund platforms with no statement extractor yet — parity may use expected workbooks you maintain locally until statements are wired.
2. FDIC insured sweep without MMF detail in PDFs — activity may stay on `he`/`bc`.
3. Sweep share class symbols — confirm via SecMaster + `money_market_fund` client config.
4. **Opening balance** — When the detail section is the configured sweep vehicle, opening balance may export as **`he` Contribution**; non-sweep MMF detail uses `mf` Purchase.

## Snapshot compare

Configured unitized sweep detail does **not** export to `mf`; snapshot compare is for non-sweep extractors you add later.