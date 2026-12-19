"""Concatenate PDFs, in the order given."""

from __future__ import annotations

from pathlib import Path

import pikepdf


def merge_pdfs(pdf_paths: list[Path], output_path: Path) -> Path:
    if not pdf_paths:
        raise ValueError("No PDFs to merge")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with pikepdf.new() as dst:
        for path in pdf_paths:
            with pikepdf.open(path) as src:
                dst.pages.extend(src.pages)
        dst.save(output_path)
    return output_path
