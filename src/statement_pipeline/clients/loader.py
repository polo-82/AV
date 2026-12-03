"""Load client YAML configuration."""

from __future__ import annotations

from pathlib import Path

import yaml

from statement_pipeline.clients.models import ClientConfig

_REPO_ROOT = Path(__file__).resolve().parents[3]


def load_client_config(client_id: str, *, repo_root: Path | None = None) -> ClientConfig:
    root = repo_root or _REPO_ROOT
    path = root / "clients" / client_id / "config.yaml"
    if not path.is_file():
        msg = f"client config not found: {path}"
        raise FileNotFoundError(msg)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        msg = "client config must be a mapping"
        raise ValueError(msg)
    return ClientConfig.model_validate(data)