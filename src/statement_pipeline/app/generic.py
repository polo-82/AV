"""Honest generic output when no custodian extractor exists."""

from __future__ import annotations

from pathlib import Path

from statement_pipeline.extractors.pdf_util import extract_page_texts


def write_generic_preview(path: Path, source: Path) -> Path:
    out = path / "generic_pages.txt"
    if source.suffix.lower() == ".pdf":
        pages = extract_page_texts(source)
        chunks = [f"=== Page {i + 1} ===\n{text}\n" for i, text in enumerate(pages)]
        out.write_text("\n".join(chunks), encoding="utf-8")
    else:
        out.write_text(
            f"No PDF text extraction for {source.name}; see design doc for supported types.\n",
            encoding="utf-8",
        )
    return out