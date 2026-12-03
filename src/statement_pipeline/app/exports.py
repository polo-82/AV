"""AV template exports present on a single statement."""

from __future__ import annotations

from pathlib import Path

from statement_pipeline.models import Statement
from statement_pipeline.pipeline.config import PipelineConfig
from statement_pipeline.pipeline.export_batch import export_merged_workbook

# slug → template id (default pipeline export slugs)
ALL_EXPORT_SLUGS: dict[str, str] = {
    "bc": "av_bank_cash_ledger",
    "de": "av_direct_equity_txn",
    "fi": "av_fixed_income_txn",
    "mf": "av_mutualfund_txn",
    "he": "av_unitized_fund",
    "pms": "av_managed_fund",
    "pe": "av_pe_fund_txn_amount",
}

_TEMPLATE_LABELS = {
    "bc": "Bank_Cash",
    "de": "Direct_Equity",
    "fi": "Fixed_Income",
    "mf": "Mutual_Fund",
    "he": "Unitized_Funds",
    "pms": "Managed_Funds",
    "pe": "PE",
}


def slugs_with_rows(statement: Statement, pipeline: PipelineConfig) -> list[str]:
    _ = pipeline
    routes = {txn.route for txn in statement.pages.txns if txn.route}
    return sorted(slug for slug, tpl in ALL_EXPORT_SLUGS.items() if tpl in routes)


def write_av_import_workbooks(
    out_dir: Path,
    statement: Statement,
    pipeline: PipelineConfig,
    *,
    client_id: str,
) -> tuple[dict[str, Path], dict[str, int], list[str]]:
    paths: dict[str, Path] = {}
    counts: dict[str, int] = {}
    issues: list[str] = []
    slugs = slugs_with_rows(statement, pipeline)
    mini = PipelineConfig(exports={s: ALL_EXPORT_SLUGS[s] for s in slugs})
    for slug in slugs:
        label = _TEMPLATE_LABELS.get(slug, slug)
        out_path = out_dir / f"{label}_import.xlsx"
        n, iss = export_merged_workbook(slug, [statement], mini, out_path)
        counts[slug] = n
        paths[slug] = out_path
        issues.extend(iss)
    return paths, counts, issues