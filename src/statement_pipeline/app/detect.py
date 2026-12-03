"""Custodian detection from statement file (local text only)."""

from __future__ import annotations

import re
from pathlib import Path

from statement_pipeline.app.types import CustodianDetection
from statement_pipeline.extractors.pdf_util import extract_page_texts

_PERSHING = ("PERSHING", "BNY MELLON", "PORTFOLIO HOLDINGS", "ACTIVITY DETAIL")
_JPM = ("JPMORGAN", "JPMORGAN CHASE", "FOR THE PERIOD")
_GOLDMAN = ("GOLDMAN SACHS", "GS ADVISORY", "GSTAXADVANTAGED")
_ACCOUNT_SUFFIX_RE = re.compile(r"\b(?:x|X)?(\d{4})\b")
_ACCOUNT_NUMBER_RE = re.compile(r"Account Number:\s*([A-Z0-9\-]+)", re.I)


def _sample_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        pages = extract_page_texts(path)
        return "\n".join(pages[:4])
    if suffix in {".txt", ".csv"}:
        return path.read_text(encoding="utf-8", errors="replace")[:80_000]
    return ""


def _suffix_hint(text: str, filename: str) -> str | None:
    for blob in (filename, text):
        if m := _ACCOUNT_NUMBER_RE.search(blob):
            tail = re.sub(r"\D", "", m.group(1))[-4:]
            if len(tail) == 4:
                return tail
        for m in _ACCOUNT_SUFFIX_RE.finditer(blob):
            return m.group(1)
    return None


def _filename_hints(name: str) -> CustodianDetection | None:
    upper = name.upper()
    if any(x in upper for x in ("GSADVISORY", "GOLDMAN", "GSTAXADVANTAGED", "GSMasterLimited")):
        return CustodianDetection(
            custodian="goldman_sachs",
            extractor_id=None,
            extractor_available=False,
            message=(
                "Goldman Sachs statements are not supported yet — no extractor registered. "
                "Generic page text is included in the zip; AV import templates were not built."
            ),
            account_suffix_hint=_suffix_hint("", name),
        )
    if "JPMORGAN" in upper or "JPM_" in upper:
        return CustodianDetection(
            custodian="jpmorgan",
            extractor_id="jpm_checking",
            extractor_available=True,
            message="Detected JPMorgan checking statement (filename hint).",
            account_suffix_hint=_suffix_hint("", name),
        )
    if "PERSHING" in upper:
        return CustodianDetection(
            custodian="pershing",
            extractor_id="pershing_brokerage",
            extractor_available=True,
            message="Detected Pershing brokerage statement (filename hint).",
            account_suffix_hint=_suffix_hint("", name),
        )
    return None


def detect_custodian(path: Path) -> CustodianDetection:
    if not path.is_file():
        return CustodianDetection(
            custodian="unknown",
            extractor_id=None,
            extractor_available=False,
            message=f"file not found: {path}",
        )
    by_name = _filename_hints(path.name)
    if by_name is not None:
        return by_name
    by_path = _filename_hints(str(path).upper())
    if by_path is not None:
        return by_path
    text = _sample_text(path).upper()
    name = path.name.upper()
    suffix = _suffix_hint(text, name)

    if any(m in text or m in name for m in _GOLDMAN):
        return CustodianDetection(
            custodian="goldman_sachs",
            extractor_id=None,
            extractor_available=False,
            message=(
                "Goldman Sachs statements are not supported yet — no extractor registered. "
                "Generic page text is included in the zip; AV import templates were not built."
            ),
            account_suffix_hint=suffix,
        )

    if any(m in text for m in _JPM):
        return CustodianDetection(
            custodian="jpmorgan",
            extractor_id="jpm_checking",
            extractor_available=True,
            message="Detected JPMorgan checking statement.",
            account_suffix_hint=suffix,
        )

    if any(m in text for m in _PERSHING):
        return CustodianDetection(
            custodian="pershing",
            extractor_id="pershing_brokerage",
            extractor_available=True,
            message="Detected Pershing brokerage statement.",
            account_suffix_hint=suffix,
        )

    if path.suffix.lower() in {".xlsx", ".xls"}:
        return CustodianDetection(
            custodian="spreadsheet",
            extractor_id=None,
            extractor_available=False,
            message=(
                "Excel workbook upload is not wired to an extractor yet. "
                "Export the custodian PDF or use the pipeline CLI for batch xlsx inputs."
            ),
            account_suffix_hint=suffix,
        )

    return CustodianDetection(
        custodian="unknown",
        extractor_id=None,
        extractor_available=False,
        message="Could not identify custodian from filename or PDF text sample.",
        account_suffix_hint=suffix,
    )