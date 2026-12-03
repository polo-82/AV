"""Discover statement files under a client input directory."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from statement_pipeline.clients.models import ClientAccount, ClientConfig
from statement_pipeline.pipeline.config import PipelineConfig


@dataclass(frozen=True)
class DiscoveredStatement:
    path: Path
    account_key: str
    account: ClientAccount


def _resolve_subdir_account(
    subdir_name: str,
    client: ClientConfig,
    pipeline: PipelineConfig,
) -> str | None:
    if subdir_name in pipeline.input_subdirs:
        key = pipeline.input_subdirs[subdir_name]
        return key if key in client.accounts else None
    if subdir_name in client.accounts:
        return subdir_name
    for key, acct in client.accounts.items():
        if acct.account_suffix in subdir_name or key.endswith(subdir_name):
            return key
    return None


def discover_statements(
    input_dir: Path,
    client: ClientConfig,
    pipeline: PipelineConfig,
) -> tuple[list[DiscoveredStatement], list[str]]:
    """Return discovered PDFs and human-readable errors for skipped paths."""
    errors: list[str] = []
    found: list[DiscoveredStatement] = []
    if not input_dir.is_dir():
        errors.append(f"input is not a directory: {input_dir}")
        return found, errors

    subdirs = sorted(p for p in input_dir.iterdir() if p.is_dir())
    if subdirs:
        for sub in subdirs:
            account_key = _resolve_subdir_account(sub.name, client, pipeline)
            if account_key is None:
                for pdf in sorted(sub.glob("*.pdf")):
                    errors.append(
                        f"{pdf}: unknown account for subdirectory {sub.name!r}; "
                        "add pipeline.input_subdirs or clients/.../config accounts"
                    )
                for pdf in sorted(sub.glob("*.PDF")):
                    errors.append(f"{pdf}: unknown account for subdirectory {sub.name!r}")
                continue
            acct = client.accounts[account_key]
            pdfs = sorted(set(sub.glob("*.pdf")) | set(sub.glob("*.PDF")))
            if not pdfs:
                errors.append(f"{sub}: no PDF statements found")
                continue
            for pdf in pdfs:
                found.append(DiscoveredStatement(pdf, account_key, acct))
        return found, errors

    for pdf in sorted(set(input_dir.glob("*.pdf")) | set(input_dir.glob("*.PDF"))):
        matched: str | None = None
        for key, acct in client.accounts.items():
            if acct.account_suffix and acct.account_suffix in pdf.name:
                matched = key
                break
        if matched is None:
            errors.append(
                f"{pdf}: could not match account_suffix from filename; "
                "use subdirectories named after account keys"
            )
            continue
        found.append(DiscoveredStatement(pdf, matched, client.accounts[matched]))
    return found, errors