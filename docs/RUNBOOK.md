# Runbook — statements to AV templates

## Install

From the repository root:

```bash
uv sync
```

## Client data (not in this repo)

- Statement PDFs and expected workbooks live under your private `golden/` tree or upload paths.
- AV snapshot xlsx exports import into `clients/<client_id>/reference/av_snapshot/` (gitignored per client).

```bash
uv run statement-pipeline av-snapshot import --client demo_client --dir /path/to/av/exports/YYYY-MM-DD
```

Without a snapshot, DE symbol resolution falls back to statement exchange codes; the statement app shows a warning on the results page.

Statement PDFs use **local OCR only** when pdfplumber text is empty (`statement_pipeline.extractors.pdf_util`).

## One-command run

```bash
uv run statement-pipeline run \
  --client demo_client \
  --input /path/to/statement/pdfs \
  --out runs/demo_client/av_exports
```

Optional flags:

- `--no-cache` — re-extract every PDF.
- `--repo-root .` — client YAML and SecMaster paths.
- `--golden-dir /path/to/golden` — enables unmatched-securities and golden-inconsistency review rows when that directory exists.

Default output directory: `runs/<client>/av_exports`.

## Outputs

| File | Purpose |
|------|---------|
| `bc_<client>.xlsx` | `av_bank_cash_ledger` rows |
| `de_<client>.xlsx` | `av_direct_equity_txn` |
| `he_<client>.xlsx` | `av_unitized_fund` |
| `mf_<client>.xlsx` | `av_mutualfund_txn` |
| `review.md` | Human summary |
| `review.csv` | Same content, filterable |

## Reading the review

1. **Errors** — unknown subdirectories, unsupported custodian/account, or mapping failures.
2. **Tie-out** — per statement: opening + cash activity vs closing (bank), or rollforward when applicable.
3. **export_rows** — row counts per AV template slug.
4. **unmatched_securities** — when `--golden-dir` is set.
5. **golden_inconsistent** — when documented in your repo and golden dir is provided.
6. **low_ocr** — source refs flagged for weak OCR confidence. The same heading is in `review.md`.
7. **Cash tie-out table** — `difference` is the raw rollforward gap and `unexplained` is what remains after a named explainer. The gap is not rewritten to zero.
8. **Warnings** — aggregate cash residuals and other review warnings. Summary counts match the rows in `review.csv`. A missing section for a row that was recorded is an error, not a silent omit.

## Tests

```bash
uv run pytest -q -m "not slow"
```