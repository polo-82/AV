"""Pytest configuration (public snapshot — no private golden PDFs)."""

from __future__ import annotations

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "slow: optional integration tests requiring local data",
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if item.get_closest_marker("slow") is None and "slow" in item.keywords:
            item.add_marker(pytest.mark.slow)
