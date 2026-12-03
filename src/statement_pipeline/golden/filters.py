"""Golden comparison filters (client policy, not production paths)."""

from __future__ import annotations


def account_excluded_from_golden(account_value: str, exclude_suffixes: frozenset[str]) -> bool:
    text = str(account_value or "")
    return any(suffix in text for suffix in exclude_suffixes)