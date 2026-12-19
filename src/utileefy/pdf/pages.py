"""Page-range specs like "1-5,7,12-15" (1-based, inclusive)."""

from __future__ import annotations


def parse_page_ranges(page_spec: str | None, total_pages: int) -> list[int]:
    """Return the sorted, unique 1-based page numbers named by *page_spec*.

    An empty spec means every page. Out-of-range or malformed parts raise
    ValueError naming the offending part.
    """
    if not page_spec or not page_spec.strip():
        return list(range(1, total_pages + 1))

    pages: set[int] = set()
    for part in page_spec.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                start_s, end_s = part.split("-", 1)
                start, end = int(start_s), int(end_s)
            else:
                start = end = int(part)
        except ValueError:
            raise ValueError(f"Invalid page spec '{part}' (use e.g. 1-5,7)") from None
        if start > end:
            raise ValueError(f"Invalid range {part} (start > end)")
        if start < 1 or end > total_pages:
            raise ValueError(f"Page(s) {part} out of bounds (1-{total_pages})")
        pages.update(range(start, end + 1))
    return sorted(pages)
