# Application design (public snapshot)

## Flows

| Surface | Input | Output |
|---------|-------|--------|
| Statement (`run_statement`) | PDF | AV import workbooks, audit, review (no tax-lot master in zip) |
| Tax-lot (`run_tax_lot`) | Custodian Excel | `tax_lot_master.xlsx` + Tie-Out sheet |

## Tax-lot Excel registry

| Step | Responsibility |
|------|----------------|
| `readers/<layout>.py` | `detect()` + `parse()` → canonical lots + source totals |
| `registry.py` | Select reader; unknown layouts error with closest match |
| `statement.py` | Build shared `Statement` |
| App + template | AV export and tie-out (custodian-agnostic) |

Shipped readers:

| `reader_id` | Notes |
|-------------|--------|
| `holdings_grid` | Holdings-style grid (original qty/cost kept as metadata only) |
| `pershing_netx_ugl` | NetX360 UGL export layout (`Current Total Cost` → cost basis) |
| `minimal_fixture` | Synthetic layout for unit tests |

Add a custodian by implementing one reader and registering it in `readers/__init__.py`. Use your own anonymized sample workbook in tests — this repository does not ship client samples.