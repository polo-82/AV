# Handover (one page)

## Purpose

**Statement flow:** Custodian PDFs → extract → map to AV YAML templates → validation, review, and audit exports (workbooks + tie-out narrative). No tax-lot master in the statement zip.

**Tax-lot flow (separate):** Custodian Excel → registered layout reader → AV `tax_lot_master` template + Tie-Out sheet. Not mixed with the PDF statement path.

## Run locally

```bash
uv sync
uv run statement-app          # http://127.0.0.1:8765
uv run pytest -q -m "not slow"   # public fast suite
```

**Private config:** Client YAML under `clients/<id>/` (accounts, tolerances, canonical tie-out modes, OCR flags). Use `clients/generic/` or `clients/demo_client/` only as shapes in this public tree.

**AV snapshot (optional, read-only):** Import dated AV exports into `clients/<id>/reference/av_snapshot/` for lookup/reconcile — keep exports **outside git**. CLI: `uv run statement-pipeline av-snapshot import --client <id> --dir <path>`. See `docs/av_readonly_lookup.md`.

## Architecture (map)

| Area | Location | Role |
|------|----------|------|
| Local UI | `app/web.py`, `app/run.py`, `app/run_tax_lot.py` | Uploads, runs, zip exports |
| PDF extractors | `extractors/pershing.py`, `extractors/jpm_*`, `extractors/pdf_util.py` | Statement parsing |
| Pipeline | `pipeline/review.py`, `pipeline/tie_out.py`, `pipeline/component_tie_out.py` | Review bundle, cash + component tie-outs |
| Templates | `templates/`, `templates/av/` | AV YAML packs; `templates/mapping.py` writer |
| Tax-lot registry | `extractors/tax_lot_excel/` | `registry.py` picks reader; `statement.py` builds `Statement` |
| Client config | `clients/models.py`, `clients/loader.py` | Typed client/account flags |
| Reference | `reference/`, `av_snapshot/` | Secmaster, AV export name helpers (snapshot on disk) |

**Add a custodian tax-lot Excel reader:** (1) New module under `extractors/tax_lot_excel/readers/<layout>.py` with `detect()` + `parse()`. (2) Append class to `REGISTERED_READERS` in `readers/__init__.py`. (3) Add a **slow** test with a real anonymized sample workbook (not committed to the public repo). See `docs/app_design.md`.

**Canonical tie-out picker:** `classify_pershing_component_tie_outs` produces candidate HE/BC modes per account; `pick_canonical_component_tie_out` (in `component_tie_out.py`) chooses the export/compare mode using per-account `tie_out_bc_canonical_modes` and defaults. Same selection drives `canonical_pershing_export_tie_outs` / tie-out compare.

## Verified state (generic)

- On the **private source repo (link held by LKH):** monthly Pershing cash tie-outs at **0.00** residual on the configured client set; full **slow** pytest suite **152 passed / 0 failed** (client PDFs, goldens, real tax-lot samples).
- **This public repo:** fast suite **27 passed / 6 skipped** (`pytest -m "not slow"`); fictional fixtures only.
- Tax-lot samples on the private set **tie** (lot MV sums vs source totals).
- **Partly sold lots:** cost basis = market value − unrealized G/L (readers preserve custodian semantics into canonical lots).

## Rules

- AV integration is **read-only** (snapshot/import lookups); no live write API in this app.
- OCR runs **locally** only.
- **No client statements, account identifiers, or AV exports** in this public repo or in third-party APIs.
- **No production deploys** — local `statement-app` only.

## Open items

| Item | Notes |
|------|--------|
| Goldman / RBC PDF extractors | Need representative PDF samples |
| AV security setup | Iberdrola rights **ES06445809V1**; America Movil ADR **US02390A1016** (public identifiers) |
| More tax-lot readers | Register as custodian Excel samples arrive |

## Where things live

| What | Where |
|------|--------|
| Public code & docs | **This repo** — https://github.com/polo-82/AV |
| Private application source | **Private source repo (link held by LKH)** — full history, goldens, slow tests |
| Client config + PDFs/Excel inputs | Private machine or private repo paths — **not** in the public tree |
| AV snapshot exports | On disk under `clients/<id>/reference/av_snapshot/` — **outside git** |