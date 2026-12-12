# AV read-only lookup (live snapshots)

AV **transaction-list exports** (xlsx) are imported as read-only reference for golden cutoffs and reconcile — not for mutating AV.

## Storage layout

```
clients/<client_id>/reference/av_snapshot/
  CURRENT.txt              # active snapshot date folder name
  YYYY-MM-DD/
    *.xlsx                   # copied exports
    snapshot.json            # normalized rows + last_posted map
```

## CLI

```bash
uv run statement-pipeline av-snapshot import --client <id> --dir /path/to/xlsx [--date YYYY-MM-DD]
uv run statement-pipeline av-snapshot status --client <id> [--date YYYY-MM-DD]
uv run statement-pipeline report av-reconcile --client <id> --out reports/av_reconcile.csv
```

## Client configuration (`clients/<client>/config.yaml`)

| Setting | Purpose |
|---------|---------|
| `av_snapshot.filename_patterns` | Optional regex → module (`bc`, `de`, `he`, `mf`, `pms`). Default patterns match AV product names (`BankCash`, `Stocks`, …). |
| `av_snapshot.reconcile_tolerance_business_days` | Per-module tolerance for `report av-reconcile` date-shift class (defaults: `he`/`bc` 5, others 3). |
| `comparison.cutoff` | Fallback comparison window when no snapshot row exists for an account/export. |

**Entity names** are taken from each export row (e.g. `Entity *`, `INVESTOR_NAME *`) — not from a single Foundation assumption. A snapshot may list **multiple entities** in `snapshot.json` → `entities[]`.

## Validation (fail fast)

On import, each workbook must:

1. Match a module via filename pattern or single-sheet name (`bc`, `de`, `he`, `mf`, `pms`).
2. Include all **required** columns for that module’s published template (`templates/av/...`), with a non-empty value in each required cell.
3. Parse a transaction date on every non-empty data row, and parse every decimal cell. A value that does not parse is an error; it is not stored as zero.
4. Reject a second identical data row in the same file. The same row in another file is counted on `duplicate_rows_skipped` and is not imported twice.

Errors name the **file**, **sheet**, and **expected template** — rows without dates are not skipped silently.

## Configuration notes

- Default entity on import is derived from export rows (`entities[]` on snapshot), not a single forced entity name.
- PMS column layout follows `av_managed_fund` template `managed_fund` sheet.
- Filename → module map defaults in `detect.py`; override via `av_snapshot.filename_patterns`.
- Reconcile date tolerance: `av_snapshot.reconcile_tolerance_business_days` in client config.

## Test fixture

`demo_client` is synthetic: minimal `bc`/`de`/`he`/`mf` rows in unit tests where applicable.