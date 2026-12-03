# Public repository guide

## What ships here

- **`src/statement_pipeline/`** — validation, templates, Pershing/JPM extractors (require your own PDFs), tax-lot Excel reader registry, FastAPI **statement-app**
- **`templates/`** — AV YAML template packs (no private sample XLS binaries)
- **`fixtures/`** — synthetic JSON statements for unit tests
- **`clients/generic/`** and **`clients/demo_client/`** — example configuration only

## What is intentionally absent

- `golden/` statement PDFs and expected workbooks
- Client-specific folders, tax-lot samples, AV snapshots, and security master drops
- Git LFS assets and parity metric scripts tied to private data

## Local app

```bash
uv run statement-app   # http://127.0.0.1:8765 — Statement upload + /tax-lot Excel path
```

Optional client id on upload: `generic` or `demo_client`.

## Adding a custodian tax-lot Excel reader

See the registry section in `docs/app_design.md`: one reader module, `detect()` + `parse()`, register in `extractors/tax_lot_excel/readers/__init__.py`, add tests with a **synthetic or anonymized** workbook you own.

## AV snapshot (optional)

```bash
uv run statement-pipeline av-snapshot import --client demo_client --dir /path/to/av/exports/YYYY-MM-DD
```

Snapshots live under `clients/<client_id>/reference/av_snapshot/` (not committed in this public repo).
