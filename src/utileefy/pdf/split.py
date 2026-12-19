"""Split a PDF into chunks of N pages"""

import logging
from pathlib import Path
from typing import List

import pikepdf

logger = logging.getLogger(__name__)


def split_pdf(pdf_path: Path, output_dir: Path, every: int) -> List[Path]:
    """
    Split a PDF into consecutive chunks of `every` pages.

    The last chunk holds the remaining pages if the page count is not a
    multiple of `every`. Pages are copied as-is (no re-rendering).

    Args:
        pdf_path: Source PDF
        output_dir: Directory to write the chunk files into
        every: Number of pages per chunk

    Returns:
        List of written file paths, in page order
    """
    if every < 1:
        raise ValueError(f"Pages per chunk must be >= 1, got {every}")

    output_dir.mkdir(parents=True, exist_ok=True)
    written: List[Path] = []

    with pikepdf.open(pdf_path) as src:
        total = len(src.pages)
        width = len(str(total))

        for start in range(0, total, every):
            end = min(start + every, total)
            out_path = output_dir / f"{pdf_path.stem}_p{start + 1:0{width}d}-{end:0{width}d}.pdf"

            with pikepdf.new() as dst:
                dst.pages.extend(src.pages[start:end])
                dst.save(out_path)

            logger.debug(f"Wrote pages {start + 1}-{end} to {out_path}")
            written.append(out_path)

    return written
