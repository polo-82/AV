"""Load default and client activity routing tables."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from statement_pipeline.routing.models import ActivityPattern, ActivityRoutingTable

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULTS_PATH = _REPO_ROOT / "config" / "activity_routing.yaml"


def _merge_patterns(
    base: list[ActivityPattern],
    override: list[ActivityPattern] | None,
) -> list[ActivityPattern]:
    if not override:
        return base
    by_class = {p.activity_class: p for p in base}
    for pattern in override:
        by_class[pattern.activity_class] = pattern
    return list(by_class.values())


def load_activity_routing(client_override: dict[str, Any] | None = None) -> ActivityRoutingTable:
    raw = yaml.safe_load(_DEFAULTS_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        msg = f"invalid activity routing defaults: {_DEFAULTS_PATH}"
        raise ValueError(msg)
    routes = dict(raw.get("routes") or {})
    patterns = [ActivityPattern.model_validate(p) for p in raw.get("patterns") or []]
    if client_override:
        routes.update(client_override.get("routes") or {})
        extra = client_override.get("patterns")
        if extra:
            patterns = _merge_patterns(
                patterns,
                [ActivityPattern.model_validate(p) for p in extra],
            )
    return ActivityRoutingTable(routes=routes, patterns=patterns)