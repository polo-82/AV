"""Config-driven statement extraction."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from statement_pipeline.clients.models import ClientConfig
from statement_pipeline.extractors.jpm_checking import extract_jpm_checking_statement
from statement_pipeline.extractors.pershing import extract_pershing_statement
from statement_pipeline.cache.statement_cache import load_or_extract_statement
from statement_pipeline.models import Statement


def extractor_for_account(client: ClientConfig, account_key: str) -> Callable[[Path], Statement]:
    acct = client.accounts[account_key]
    inst = acct.institution.strip().lower()
    stype = acct.statement_type.strip().lower()
    if "jpm" in inst and stype == "bank":
        return lambda p: extract_jpm_checking_statement(p, client=client, account_key=account_key)
    if stype == "brokerage" and "pershing" in inst:
        return lambda p: extract_pershing_statement(p, client=client, account_key=account_key)
    msg = (
        f"no extractor for account {account_key!r} "
        f"(institution={acct.institution!r}, statement_type={acct.statement_type!r})"
    )
    raise ValueError(msg)


def extract_statement(
    pdf: Path,
    client: ClientConfig,
    account_key: str,
    *,
    cache_dir: Path,
    use_cache: bool,
) -> Statement:
    fn = extractor_for_account(client, account_key)
    return load_or_extract_statement(pdf, fn, cache_dir=cache_dir, use_cache=use_cache)