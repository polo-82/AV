"""Load AV SecMaster for a client, including optional lookup overlay records."""

from __future__ import annotations

from statement_pipeline.clients.models import ClientConfig
from statement_pipeline.reference.av_secmaster import AvSecurityMaster, resolve_av_directory
from statement_pipeline.reference.lookup_overlay import (
    load_lookup_overlay,
    overlay_index,
    overlay_records,
    resolve_default_overlay_path,
)


def load_client_secmaster(client: ClientConfig) -> AvSecurityMaster | None:
    base = client.av_secmaster_dir()
    if not base:
        return None
    try:
        directory = resolve_av_directory(base)
    except FileNotFoundError:
        return None
    extra: list = []
    overlay_path = resolve_default_overlay_path(directory)
    if overlay_path and overlay_path.is_file():
        overlay = load_lookup_overlay(overlay_path)
        extra = overlay_records(overlay.rows)
    return AvSecurityMaster(directory, extra_records=extra or None)


def client_overlay_index(client: ClientConfig) -> dict:
    base = client.av_secmaster_dir()
    if not base:
        return {}
    try:
        directory = resolve_av_directory(base)
    except FileNotFoundError:
        return {}
    overlay_path = resolve_default_overlay_path(directory)
    if not overlay_path or not overlay_path.is_file():
        return {}
    overlay = load_lookup_overlay(overlay_path)
    return overlay_index(overlay.rows)