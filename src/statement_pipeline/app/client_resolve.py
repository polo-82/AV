"""Resolve ClientConfig and account_key for an uploaded statement."""

from __future__ import annotations

from pathlib import Path

from statement_pipeline.app.detect import CustodianDetection
from statement_pipeline.clients.loader import load_client_config
from statement_pipeline.clients.models import ClientConfig


def _repo_root(explicit: Path | None) -> Path:
    return explicit or Path(__file__).resolve().parents[3]


def resolve_client_config(
    *,
    client_id: str | None,
    detection: CustodianDetection,
    repo_root: Path | None,
) -> ClientConfig:
    root = _repo_root(repo_root)
    candidates: list[str] = []
    if client_id:
        candidates.append(client_id)
    candidates.append("generic")
    seen: set[str] = set()
    for cid in candidates:
        if cid in seen:
            continue
        seen.add(cid)
        try:
            return load_client_config(cid, repo_root=root)
        except (FileNotFoundError, ValueError):
            continue
    msg = "no client configuration available (expected clients/generic/config.yaml)"
    raise FileNotFoundError(msg)


def resolve_account_key(
    client: ClientConfig,
    *,
    account_key: str | None,
    detection: CustodianDetection,
) -> str:
    if account_key and account_key in client.accounts:
        return account_key
    suffix = detection.account_suffix_hint or ""
    for key, acct in client.accounts.items():
        if suffix and acct.account_suffix == suffix:
            return key
    if detection.extractor_id == "jpm_checking":
        for key, acct in client.accounts.items():
            if acct.statement_type == "bank":
                return key
    if detection.extractor_id == "pershing_brokerage":
        for key, acct in client.accounts.items():
            if acct.statement_type == "brokerage" and acct.institution.lower().startswith(
                "pershing"
            ):
                return key
    if len(client.accounts) == 1:
        return next(iter(client.accounts))
    msg = (
        f"could not resolve account_key for custodian {detection.custodian!r} "
        f"(suffix hint {suffix!r}); pass account_key explicitly"
    )
    raise ValueError(msg)