"""Client AV snapshot import settings."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class AvSnapshotFilenamePattern(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: str
    module: str


class AvSnapshotSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename_patterns: list[AvSnapshotFilenamePattern] = Field(default_factory=list)
    reconcile_tolerance_business_days: dict[str, int] = Field(
        default_factory=lambda: {"default": 3, "he": 5, "bc": 5},
    )