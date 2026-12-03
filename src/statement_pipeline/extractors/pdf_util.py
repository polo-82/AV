"""PDF text extraction helpers (local deterministic; OCR fallback uses Tesseract only)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

import pdfplumber

_OCR_CONFIDENCE_REVIEW_THRESHOLD = 60.0
_OCR_PIPELINE_VERSION = 3
_DEFAULT_OCR_DPI = int(os.environ.get("STATEMENT_PIPELINE_OCR_DPI", "200"))
_SCAN_ONLY_OCR_DPI = int(os.environ.get("STATEMENT_PIPELINE_SCAN_OCR_DPI", "300"))
_OCR_CMD_TIMEOUT_SEC = int(os.environ.get("STATEMENT_PIPELINE_OCR_TIMEOUT_SEC", "180"))
_PAGES_CACHE_DIR = Path(".statement_cache") / "pages"
_PAGE_OCR_CACHE_DIR = Path(".statement_cache") / "page_ocr"
_MIME_PDF_DIR = Path(".statement_cache") / "mime_pdfs"


@dataclass(frozen=True)
class ExtractedPage:
    """One page of text with provenance for validation / review."""

    page_no: int
    text: str
    from_ocr: bool = False
    ocr_confidence: float | None = None

    @property
    def low_confidence(self) -> bool:
        if not self.from_ocr:
            return False
        if self.ocr_confidence is None:
            return True
        return self.ocr_confidence < _OCR_CONFIDENCE_REVIEW_THRESHOLD


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_pdf_path(path: Path) -> Path:
    """Return a path pdfplumber/pdftotext can read (unwrap MIME multipart envelopes)."""
    raw = path.read_bytes()
    if raw.startswith(b"%PDF"):
        return path
    offset = raw.find(b"%PDF")
    if offset < 0:
        return path
    digest = hashlib.sha256(raw).hexdigest()[:40]
    dest = _MIME_PDF_DIR / f"{digest}.pdf"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.is_file():
        dest.write_bytes(raw[offset:])
    return dest


def _page_texts_pdftotext(path: Path) -> list[str]:
    pdftotext = shutil.which("pdftotext")
    if pdftotext is None:
        return []
    try:
        result = subprocess.run(
            [pdftotext, "-layout", str(path), "-"],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return []
    full = result.stdout
    if "\f" in full:
        return [chunk.strip() for chunk in full.split("\f")]
    return [full.strip()] if full.strip() else []


def _page_texts_pdfplumber(path: Path) -> list[str]:
    try:
        with pdfplumber.open(path) as pdf:
            return [page.extract_text() or "" for page in pdf.pages]
    except Exception:
        return []


def _pdf_page_count(path: Path) -> int:
    pdfinfo = shutil.which("pdfinfo")
    if pdfinfo is None:
        return 1
    try:
        result = subprocess.run(
            [pdfinfo, str(path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return 1
    for line in result.stdout.splitlines():
        if line.startswith("Pages:"):
            return max(1, int(line.split(":", 1)[1].strip()))
    return 1


def _ocr_page_cache_path(pdf_sha: str, page_no: int, *, dpi: int) -> Path:
    return _PAGE_OCR_CACHE_DIR / f"v{_OCR_PIPELINE_VERSION}" / pdf_sha / f"{dpi}-{page_no:04d}.json"


def _ocr_quality_score(text: str) -> int:
    upper = text.upper()
    return (
        upper.count("/")
        + upper.count("DIVIDEND")
        + upper.count("PURCHASED")
        + upper.count("SOLD")
        + upper.count("USD")
        + len(text) // 80
    )


def _preprocess_ocr_image(src: Path, dest: Path) -> Path:
    try:
        from PIL import Image, ImageFilter, ImageOps

        im = Image.open(src)
        gray = ImageOps.grayscale(im)
        gray = ImageOps.autocontrast(gray)
        gray = gray.filter(ImageFilter.SHARPEN)
        gray.save(dest)
        return dest
    except Exception:
        shutil.copy2(src, dest)
        return dest


def _ocr_image_variants(image_path: Path, work_dir: Path) -> list[Path]:
    pre = work_dir / "preprocessed.png"
    _preprocess_ocr_image(image_path, pre)
    variants = [pre]
    try:
        from PIL import Image

        im = Image.open(pre)
        width, height = im.size
        if width > 400:
            left = im.crop((0, 0, int(width * 0.55), height))
            right = im.crop((int(width * 0.45), 0, width, height))
            left_path = work_dir / "crop-left.png"
            right_path = work_dir / "crop-right.png"
            left.save(left_path)
            right.save(right_path)
            variants.extend([left_path, right_path])
    except Exception:
        pass
    return variants


def _tesseract_once(image_path: Path, *, psm: str, env: dict[str, str]) -> str:
    tesseract = shutil.which("tesseract")
    if tesseract is None:
        return ""
    try:
        txt = subprocess.run(
            [tesseract, str(image_path), "stdout", "-l", "eng", "--psm", psm],
            check=True,
            capture_output=True,
            text=True,
            timeout=_OCR_CMD_TIMEOUT_SEC,
            env=env,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return ""
    return txt.stdout.strip()


def _run_tesseract(
    image_path: Path,
    *,
    work_dir: Path | None = None,
    scan_page: bool = False,
) -> tuple[str, float]:
    tesseract = shutil.which("tesseract")
    if tesseract is None:
        return "", 0.0
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    var_dir = work_dir or image_path.parent
    if scan_page:
        variants = _ocr_image_variants(image_path, var_dir)
        psms = ("6", "4", "11", "3")
    else:
        pre = var_dir / "preprocessed.png"
        _preprocess_ocr_image(image_path, pre)
        variants = [pre]
        psms = ("6", "4", "11")
    combined_parts: list[str] = []
    for variant in variants:
        best_text = ""
        variant_score = -1
        for psm in psms:
            text = _tesseract_once(variant, psm=psm, env=env)
            score = _ocr_quality_score(text)
            if score > variant_score:
                variant_score = score
                best_text = text
        if best_text:
            combined_parts.append(best_text)
    if scan_page:
        combined = "\n".join(combined_parts)
    else:
        combined = combined_parts[0] if combined_parts else ""
    confidence = 75.0 if combined else 0.0
    return combined, confidence


def _render_page_png(path: Path, page_no: int, dest: Path, *, dpi: int) -> bool:
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm is None:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    prefix = dest.with_suffix("")
    try:
        subprocess.run(
            [
                pdftoppm,
                "-r",
                str(dpi),
                "-f",
                str(page_no),
                "-l",
                str(page_no),
                "-png",
                "-singlefile",
                str(path),
                str(prefix),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return False
    rendered = Path(f"{prefix}.png")
    if not rendered.is_file():
        return False
    rendered.replace(dest)
    return dest.is_file()


def _ocr_page(
    path: Path,
    page_no: int,
    *,
    pdf_sha: str | None = None,
    use_cache: bool = True,
    dpi: int = _DEFAULT_OCR_DPI,
) -> tuple[str, float]:
    """Run local Tesseract on a single PDF page (1-based page_no)."""
    digest = pdf_sha or sha256_file(path)
    cache_path = _ocr_page_cache_path(digest, page_no, dpi=dpi)
    if use_cache and cache_path.is_file():
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            return str(payload.get("text", "")), float(payload.get("confidence", 0.0))
        except (json.JSONDecodeError, TypeError, ValueError):
            pass

    import tempfile

    with tempfile.TemporaryDirectory(prefix="sp-ocr-") as tmp:
        tmp_path = Path(tmp)
        image_path = tmp_path / "page.png"
        if not _render_page_png(path, page_no, image_path, dpi=dpi):
            return "", 0.0
        text, confidence = _run_tesseract(
            image_path,
            work_dir=tmp_path,
            scan_page=dpi >= _SCAN_ONLY_OCR_DPI,
        )

    if use_cache:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"text": text, "confidence": confidence}),
            encoding="utf-8",
        )
    return text.strip(), confidence


def _pages_cache_path(path: Path, cache_dir: Path) -> Path:
    return cache_dir / f"v{_OCR_PIPELINE_VERSION}-{sha256_file(path)}.json"


def _load_pages_cache(cache_path: Path) -> list[ExtractedPage] | None:
    if not cache_path.is_file():
        return None
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        return [ExtractedPage(**item) for item in raw]
    except (json.JSONDecodeError, TypeError, ValueError):
        return None


def _save_pages_cache(cache_path: Path, pages: list[ExtractedPage]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps([asdict(p) for p in pages], ensure_ascii=False),
        encoding="utf-8",
    )


def _extract_pages_uncached(path: Path, *, use_ocr_cache: bool = True) -> list[ExtractedPage]:
    pdf_path = resolve_pdf_path(path)
    pdf_sha = sha256_file(path)
    blobs = _page_texts_pdftotext(pdf_path)
    text_chars = sum(len(b.strip()) for b in blobs)
    scan_only_pages = len(blobs) > 1 and all(not b.strip() for b in blobs)
    ocr_dpi = _SCAN_ONLY_OCR_DPI if scan_only_pages or text_chars < 200 else _DEFAULT_OCR_DPI

    if text_chars < 200:
        if scan_only_pages:
            pass
        else:
            plumber = _page_texts_pdfplumber(pdf_path)
            if sum(len(b.strip()) for b in plumber) > text_chars:
                blobs = plumber
                text_chars = sum(len(b.strip()) for b in blobs)

    if text_chars < 200 and not blobs:
        page_count = _pdf_page_count(pdf_path)
        blobs = [""] * page_count

    if not blobs:
        blobs = [""]

    ocr_available = shutil.which("tesseract") is not None and shutil.which("pdftoppm") is not None
    out: list[ExtractedPage] = []

    for idx, blob in enumerate(blobs, start=1):
        if blob.strip():
            out.append(ExtractedPage(page_no=idx, text=blob, from_ocr=False))
            continue
        if ocr_available:
            ocr_text, conf = _ocr_page(
                pdf_path,
                idx,
                pdf_sha=pdf_sha,
                use_cache=use_ocr_cache,
                dpi=ocr_dpi,
            )
            out.append(
                ExtractedPage(
                    page_no=idx,
                    text=ocr_text,
                    from_ocr=True,
                    ocr_confidence=conf if ocr_text.strip() else 0.0,
                )
            )
        else:
            out.append(ExtractedPage(page_no=idx, text="", from_ocr=False))

    if len(out) == 1 and not out[0].text.strip() and ocr_available:
        total = _pdf_page_count(pdf_path)
        if total > 1:
            out = []
            for page_no in range(1, total + 1):
                ocr_text, conf = _ocr_page(
                    pdf_path,
                    page_no,
                    pdf_sha=pdf_sha,
                    use_cache=use_ocr_cache,
                    dpi=ocr_dpi,
                )
                out.append(
                    ExtractedPage(
                        page_no=page_no,
                        text=ocr_text,
                        from_ocr=True,
                        ocr_confidence=conf if ocr_text.strip() else 0.0,
                    )
                )
    return out


def extract_pages(
    path: Path,
    *,
    cache_dir: Path = _PAGES_CACHE_DIR,
    use_cache: bool = True,
) -> list[ExtractedPage]:
    """Extract text per page; use local OCR when no text layer exists."""
    cache_path = _pages_cache_path(path, cache_dir)
    cached = _load_pages_cache(cache_path) if use_cache else None
    if cached is not None:
        return cached

    out = _extract_pages_uncached(path, use_ocr_cache=use_cache)
    if use_cache and any(p.text.strip() for p in out):
        _save_pages_cache(cache_path, out)
    return out


def extract_page_texts(path: Path) -> list[str]:
    """Return one text blob per page (legacy API)."""
    return [page.text for page in extract_pages(path)]


def page_provenance(pages: list[ExtractedPage], page_no: int) -> ExtractedPage | None:
    for page in pages:
        if page.page_no == page_no:
            return page
    return None