"""Registered custodian tax-lot Excel readers (add new layouts here)."""

from __future__ import annotations

from statement_pipeline.extractors.tax_lot_excel.readers.holdings_grid import HoldingsGridReader
from statement_pipeline.extractors.tax_lot_excel.readers.minimal_fixture import MinimalFixtureReader
from statement_pipeline.extractors.tax_lot_excel.readers.pershing_netx_ugl import (
    PershingNetxUglReader,
)

REGISTERED_READERS: tuple[type, ...] = (
    PershingNetxUglReader,
    HoldingsGridReader,
    MinimalFixtureReader,
)

READER_INSTANCES = tuple(cls() for cls in REGISTERED_READERS)