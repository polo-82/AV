"""Zip run artifacts."""

from __future__ import annotations

import zipfile
from pathlib import Path


def write_zip(zip_path: Path, artifacts: dict[str, Path]) -> Path:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, path in sorted(artifacts.items()):
            if path.is_file():
                zf.write(path, arcname=path.name)
    return zip_path