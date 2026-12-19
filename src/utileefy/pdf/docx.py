"""Custom PDF to DOCX converter: positional analysis over pdfplumber's text.

Reconstructs headings, bullets, tables and bold text from where the text sits
and what size it is. The page text comes from utileefy.pdf.layout, which reads
it with pdfplumber (MIT); bold is recognised from the font name.

Styling closely mirrors the source PDF:
  - Exact font sizes (16.5 / 13.5 / 12 / 10.5 pt)
  - Matched paragraph spacing from measured block gaps
  - Horizontal rules detected from PDF vector drawings
  - Blockquote left border from PDF vertical-bar drawing
  - Calibri used as a clean sans-serif stand-in for anonymous Type3 fonts
"""

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pdfplumber

from utileefy.pdf.layout import filled_rects, page_text

logger = logging.getLogger(__name__)

# ── Layout constants ──────────────────────────────────────────────────────────

_MAIN_X   = 36    # main body / headings
_QUOTE_X  = 57    # block-quote indent
_BULLET_X = 66    # bullet / list items
_X_TOL    = 8     # tolerance for X comparisons (pts)

_SIZE_H1  = 15.0  # ≥15pt  → Heading 1 (title)
_SIZE_H2  = 12.5  # 12.5–15pt → Heading 2

# Font name used in output (closest common sans-serif to typical web-export fonts)
_FONT = 'Calibri'


# ── Data helpers ──────────────────────────────────────────────────────────────

@dataclass
class _Block:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    size: float       # dominant font size
    first_font: str   # font of the first span (bold detection)


# ── Converter ─────────────────────────────────────────────────────────────────

class PDFToDocxConverter:
    """Convert PDF to DOCX with faithful visual styling."""

    def convert(
        self,
        pdf_path: Path,
        output_path: Path,
        pages: Optional[list] = None,
    ) -> Path:
        try:
            from docx import Document
        except ImportError:
            raise ImportError(
                "python-docx is required. Install it with: pip install python-docx"
            )

        output_path.parent.mkdir(parents=True, exist_ok=True)

        doc = Document()
        self._setup_styles(doc)

        with pdfplumber.open(str(pdf_path)) as pdf:
            page_indices = pages if pages is not None else range(len(pdf.pages))
            for idx in page_indices:
                if idx >= len(pdf.pages):
                    continue
                logger.debug(f"Processing page {idx + 1}")
                self._process_page(pdf.pages[idx], doc)

        doc.save(str(output_path))
        logger.info(f"Converted: {pdf_path.name} → {output_path.name}")
        return output_path

    # ── Style setup ───────────────────────────────────────────────────────────

    def _setup_styles(self, doc) -> None:
        from docx.shared import Pt, RGBColor
        from docx.oxml.ns import qn
        from docx.oxml import OxmlElement

        s = doc.styles

        def _font(style, size_pt: float, bold: bool = False,
                  space_before: float = 0, space_after: float = 8,
                  keep_with_next: bool = False) -> None:
            style.font.name = _FONT
            style.font.size = Pt(size_pt)
            style.font.bold = bold
            style.font.color.rgb = RGBColor(0, 0, 0)
            pf = style.paragraph_format
            pf.space_before = Pt(space_before)
            pf.space_after  = Pt(space_after)
            if keep_with_next:
                pf.keep_with_next = True

        # Title  (PDF: 16.5pt, top of page)
        _font(s['Heading 1'], 16.5, bold=True,
              space_before=0, space_after=16, keep_with_next=True)

        # Section heading  (PDF: 13.5pt)
        _font(s['Heading 2'], 13.5, bold=True,
              space_before=0, space_after=8, keep_with_next=True)

        # Sub-section / phase heading  (PDF: 12pt bold)
        _font(s['Heading 3'], 12.0, bold=True,
              space_before=14, space_after=4, keep_with_next=True)

        # Body text  (PDF: 12pt regular)
        _font(s['Normal'], 12.0, bold=False,
              space_before=0, space_after=10)

        # Bullet list  (PDF: 12pt, ~6–10pt between items)
        _font(s['List Bullet'], 12.0, bold=False,
              space_before=0, space_after=4)
        s['List Bullet'].paragraph_format.left_indent = Pt(18)

        # Numbered list  (PDF: 12pt, same spacing as bullets)
        _font(s['List Number'], 12.0, bold=False,
              space_before=0, space_after=4)
        s['List Number'].paragraph_format.left_indent = Pt(18)

        # Block-quote with left border  (PDF: vertical black bar at x≈42–45)
        try:
            q = s['Quote']
        except KeyError:
            q = s.add_style('Quote', 1)
        _font(q, 12.0, bold=False, space_before=8, space_after=8)
        q.paragraph_format.left_indent  = Pt(18)
        q.paragraph_format.right_indent = Pt(18)
        # Add 3pt solid left border (mirrors the PDF's 3pt vertical bar)
        pPr = q.element.get_or_add_pPr()
        pBdr = OxmlElement('w:pBdr')
        left = OxmlElement('w:left')
        left.set(qn('w:val'),   'single')
        left.set(qn('w:sz'),    '18')       # 18 eighths-of-pt = 2.25pt
        left.set(qn('w:space'), '6')
        left.set(qn('w:color'), '000000')
        pBdr.append(left)
        pPr.append(pBdr)

        # Horizontal Rule style (empty paragraph with bottom border)
        try:
            hr = s['HR']
        except KeyError:
            hr = s.add_style('HR', 1)
        hr.font.size = Pt(2)
        hr.paragraph_format.space_before = Pt(6)
        hr.paragraph_format.space_after  = Pt(6)
        pPr2 = hr.element.get_or_add_pPr()
        pBdr2 = OxmlElement('w:pBdr')
        bot = OxmlElement('w:bottom')
        bot.set(qn('w:val'),   'single')
        bot.set(qn('w:sz'),    '6')         # 0.75pt  — matches PDF line weight
        bot.set(qn('w:space'), '1')
        bot.set(qn('w:color'), '000000')
        pBdr2.append(bot)
        pPr2.append(pBdr2)

    # ── Horizontal rule detection ─────────────────────────────────────────────

    def _get_hr_ys(self, page) -> list:
        """Return Y positions (midpoint) of horizontal rules on the page.

        Horizontal rules in the PDF are thin wide filled rectangles
        (width > 200pt, height < 3pt).
        """
        hrs = []
        for x0, y0, x1, y1 in filled_rects(page):
            # Section-separator HRs span the full text column (≥500pt).
            # Table grid lines are shorter (<300pt) — exclude them.
            if x1 - x0 >= 500 and y1 - y0 < 3:
                hrs.append((y0 + y1) / 2)
        return sorted(hrs)

    # ── Bold font detection ────────────────────────────────────────────────────

    _BOLD = re.compile(r'bold|black|heavy|semibold|demi', re.I)

    def _detect_bold_fonts(self, text: dict) -> set:
        """Fonts on the page whose name says bold (Calibri-Bold, Arial,Bold…)."""
        return {span['font'] for b in text['blocks'] for line in b['lines']
                for span in line['spans'] if self._BOLD.search(span['font'] or '')}

    # ── Block extraction ──────────────────────────────────────────────────────

    def _extract_blocks(self, d: dict) -> list:
        """Extract text blocks, splitting multi-column blocks by line x0.

        A block can hold a whole table row, its cells packed as separate lines
        at different x positions. We cluster those lines by x0 so each column
        cell becomes its own _Block.
        """
        blocks = []

        for b in d.get('blocks', []):
            # Collect per-line data
            line_data = []
            for line in b.get('lines', []):
                lb = line['bbox']
                line_data.append({
                    'x0': lb[0], 'y0': lb[1], 'x1': lb[2], 'y1': lb[3],
                    'spans': line.get('spans', []),
                })

            if not line_data:
                continue

            # Cluster lines by x0 (tolerance 20pt).
            # A gap > 20pt means a different column; same paragraph lines share x0.
            clusters: list = []  # [{'cx': float, 'lines': [...]}]
            for ld in line_data:
                placed = False
                for cl in clusters:
                    if abs(ld['x0'] - cl['cx']) <= 20:
                        cl['lines'].append(ld)
                        placed = True
                        break
                if not placed:
                    clusters.append({'cx': ld['x0'], 'lines': [ld]})

            for cl in sorted(clusters, key=lambda c: c['cx']):
                sizes = []
                first_font = None
                line_texts = []
                x0_v, x1_v, y0_v, y1_v = [], [], [], []

                for ld in cl['lines']:
                    x0_v.append(ld['x0']); x1_v.append(ld['x1'])
                    y0_v.append(ld['y0']); y1_v.append(ld['y1'])
                    line_text = ''
                    for span in ld['spans']:
                        t = span.get('text', '')
                        line_text += t
                        if t.strip():
                            sizes.append(span['size'])
                            if first_font is None:
                                first_font = span.get('font', '')
                    line_texts.append(line_text)

                if not sizes:
                    continue

                assembled = ' '.join(
                    ' '.join(ln.split()) for ln in line_texts if ln.strip()
                )
                if not assembled:
                    continue

                dominant_size = max(set(sizes), key=sizes.count)
                blocks.append(_Block(
                    text=assembled,
                    x0=min(x0_v), y0=min(y0_v),
                    x1=max(x1_v), y1=max(y1_v),
                    size=dominant_size,
                    first_font=first_font or '',
                ))

        return blocks

    # ── Continuation merging ──────────────────────────────────────────────────

    def _merge_continuations(self, blocks: list, page_width: float = 612.0) -> list:
        if not blocks:
            return blocks

        cutoff_threshold = page_width - 90

        merged: list = [blocks[0]]
        for blk in blocks[1:]:
            prev = merged[-1]
            y_gap = blk.y0 - prev.y1

            same_indent    = abs(blk.x0 - prev.x0) <= _X_TOL
            numbered_cont  = (
                abs(prev.x0 - 47) <= _X_TOL
                and abs(blk.x0 - _BULLET_X) <= _X_TOL
            )
            prev_cut_off   = prev.x1 >= cutoff_threshold
            is_new_heading = blk.size >= _SIZE_H2
            starts_new     = self._looks_like_new_bullet(blk.text)
            is_paren_frag  = (
                blk.text.startswith('(')
                and blk.text.rstrip('.').endswith(')')
                and len(blk.text) < 50
            )

            if (
                (prev_cut_off or is_paren_frag)
                and (same_indent or numbered_cont)
                and y_gap < 28
                and not is_new_heading
                and not starts_new
            ):
                merged[-1] = _Block(
                    text=prev.text + ' ' + blk.text,
                    x0=prev.x0, y0=prev.y0,
                    x1=blk.x1,
                    y1=blk.y1,
                    size=prev.size,
                    first_font=prev.first_font,
                )
            else:
                merged.append(blk)

        return merged

    def _looks_like_new_bullet(self, text: str) -> bool:
        if not text:
            return False
        if text[0] in ('•', '–', '-', '→', '✓', '✗', '*'):
            return True
        if re.match(r'^[A-Z][a-zA-Z /()–-]{1,30}:', text):
            return True
        if re.match(r'^(Tier\s+\d|[A-Z]\d)', text):
            return True
        return False

    # ── Table detection ────────────────────────────────────────────────────────

    def _find_table_blocks(self, blocks: list) -> set:
        table_ids: set = set()
        n = len(blocks)
        for i in range(n):
            for j in range(i + 1, n):
                a, b_ = blocks[i], blocks[j]
                # tol=10: tight enough to exclude paragraphs just above a table
                # (a 20pt gap would pull in paragraph text that ends ~19pt above
                # the table header row, which caused intro text to appear as a row)
                if self._y_overlap(a, b_, tol=10) and abs(a.x0 - b_.x0) > 80:
                    table_ids.add(id(a))
                    table_ids.add(id(b_))
        return table_ids

    def _group_table_blocks(self, table_blocks: list) -> list:
        """Split a flat list of table blocks into separate per-table groups.

        Two tables on the same page are separated by a Y gap larger than any
        within-table continuation line gap (~18–20pt).  We use 35pt as the
        threshold so consecutive rows (gap ≤ 25pt) always stay together.
        """
        if not table_blocks:
            return []
        sorted_blks = sorted(table_blocks, key=lambda b: b.y0)
        groups: list = [[sorted_blks[0]]]
        y1_max = sorted_blks[0].y1
        for blk in sorted_blks[1:]:
            if blk.y0 - y1_max > 35:
                groups.append([blk])
            else:
                groups[-1].append(blk)
            y1_max = max(y1_max, blk.y1)
        return groups

    def _y_overlap(self, a: _Block, b_: _Block, tol: float = 4.0) -> bool:
        return a.y0 < b_.y1 + tol and b_.y0 < a.y1 + tol

    def _build_table(self, table_blocks: list, page_width: float = 612.0):
        # Cluster block x0 values into column positions (round to nearest 10pt first)
        xs_rounded = sorted(set(round(b.x0 / 10) * 10 for b in table_blocks))
        col_rounded: list = []
        for x in xs_rounded:
            if not col_rounded or x - col_rounded[-1] > 15:
                col_rounded.append(x)

        # Use actual average x0 per cluster for accurate column widths
        cols: list = []
        for cx in col_rounded:
            matching = [b.x0 for b in table_blocks
                        if abs(round(b.x0 / 10) * 10 - cx) <= 10]
            cols.append(sum(matching) / len(matching) if matching else float(cx))

        max_right_x = max(b.x1 for b in table_blocks)
        # For full-width tables (starting near the left margin), extend to the
        # page right margin so the last column isn't under-sized due to short text.
        if cols and abs(cols[0] - _MAIN_X) <= 20:
            max_right_x = max(max_right_x, page_width - _MAIN_X)

        def col_idx(b: _Block) -> int:
            best = 0
            for i, cx in enumerate(cols):
                if abs(b.x0 - cx) < abs(b.x0 - cols[best]):
                    best = i
            return best

        tb_sorted = sorted(table_blocks, key=lambda b: b.y0)
        row_groups: list = []
        current_row: list = []
        last_y = None
        for b in tb_sorted:
            if last_y is None or b.y0 - last_y < 25:
                current_row.append(b)
            else:
                row_groups.append(current_row)
                current_row = [b]
            last_y = b.y0
        if current_row:
            row_groups.append(current_row)

        max_col = len(cols)
        result_rows: list = []
        for group in row_groups:
            if len(group) == 1 and (group[0].x1 - group[0].x0) > 200 and max_col > 1:
                parts = re.split(r'  +', group[0].text)
                row = [(parts[i].strip() if i < len(parts) else '') for i in range(max_col)]
            else:
                cell_texts: dict = {}
                for b in group:
                    ci = col_idx(b)
                    cell_texts[ci] = (cell_texts.get(ci, '') + ' ' + b.text).strip()
                row = [cell_texts.get(c, '') for c in range(max_col)]
            result_rows.append(row)

        return result_rows, max_col, cols, max_right_x

    # ── Page processing ────────────────────────────────────────────────────────

    def _process_page(self, page, doc) -> None:
        text = page_text(page)
        width = text['width']
        bold_fonts = self._detect_bold_fonts(text)
        hr_ys = self._get_hr_ys(page)
        blocks = self._extract_blocks(text)
        if not blocks:
            return
        # PDF content streams are not always in visual (top-to-bottom) order.
        # Sort by y0 so that out-of-order blocks (e.g. code boxes, flow diagrams
        # stored at the end of the stream) render in correct reading order.
        blocks.sort(key=lambda b: b.y0)
        blocks = self._merge_continuations(blocks, width)

        table_id_set = self._find_table_blocks(blocks)
        table_blocks = [b for b in blocks if id(b) in table_id_set]
        # Split into separate per-table groups (multiple tables can appear per page)
        table_groups = self._group_table_blocks(table_blocks)
        # Map each block id → its group index for O(1) lookup in the render loop
        block_to_group: dict = {}
        for gi, grp in enumerate(table_groups):
            for b in grp:
                block_to_group[id(b)] = gi
        rendered_groups: set = set()
        prev_y1 = 0.0

        for blk in blocks:
            # Insert horizontal rules that fall between the previous and current block
            for hr_y in hr_ys:
                if prev_y1 < hr_y < blk.y0:
                    doc.add_paragraph('', style='HR')

            if id(blk) in table_id_set:
                gi = block_to_group[id(blk)]
                if gi not in rendered_groups:
                    self._render_table(table_groups[gi], doc, width)
                    rendered_groups.add(gi)
                prev_y1 = blk.y1
                continue

            self._render_paragraph(blk, bold_fonts, doc)
            prev_y1 = blk.y1

    # ── Table rendering ────────────────────────────────────────────────────────

    def _render_table(self, table_blocks: list, doc, page_width: float = 612.0) -> None:
        from docx.shared import Pt
        from docx.oxml.ns import qn
        from docx.oxml import OxmlElement

        rows, ncols, cols, max_right_x = self._build_table(table_blocks, page_width)
        if ncols < 2 or not rows:
            for b in sorted(table_blocks, key=lambda b: (b.y0, b.x0)):
                doc.add_paragraph(b.text)
            return

        # ── Proportional column widths ──────────────────────────────────────
        # Scale PDF column positions to DOCX twips (9360 twips = 6.5" content width)
        _DOCX_WIDTH = 9360  # twips
        col_rights = list(cols[1:]) + [max_right_x]
        col_widths_pt = [col_rights[i] - cols[i] for i in range(ncols)]
        total_pt = sum(col_widths_pt)
        col_widths_twips = [round(_DOCX_WIDTH * w / total_pt) for w in col_widths_pt]
        # Fix any rounding drift so columns sum exactly to DOCX width
        col_widths_twips[-1] += _DOCX_WIDTH - sum(col_widths_twips)

        table = doc.add_table(rows=0, cols=ncols)
        table.style = 'Table Grid'

        # Set w:tblGrid column definitions
        tblGrid = OxmlElement('w:tblGrid')
        for w in col_widths_twips:
            gridCol = OxmlElement('w:gridCol')
            gridCol.set(qn('w:w'), str(w))
            tblGrid.append(gridCol)
        existing_grid = table._tbl.find(qn('w:tblGrid'))
        if existing_grid is not None:
            table._tbl.remove(existing_grid)
        tblPr = table._tbl.find(qn('w:tblPr'))
        if tblPr is not None:
            tblPr.addnext(tblGrid)
        else:
            table._tbl.insert(0, tblGrid)

        for row_idx, row_texts in enumerate(rows):
            cells = table.add_row().cells
            for ci, txt in enumerate(row_texts[:ncols]):
                cell = cells[ci]
                cell.text = txt
                # Set explicit cell width (w:tcW)
                tcPr = cell._tc.get_or_add_tcPr()
                existing_tcW = tcPr.find(qn('w:tcW'))
                if existing_tcW is not None:
                    tcPr.remove(existing_tcW)
                tcW = OxmlElement('w:tcW')
                tcW.set(qn('w:w'), str(col_widths_twips[ci]))
                tcW.set(qn('w:type'), 'dxa')
                tcPr.append(tcW)
                # Style: 10.5pt Calibri; bold header row
                for para in cell.paragraphs:
                    for run in para.runs:
                        run.font.name = _FONT
                        run.font.size = Pt(10.5)
                        run.font.bold = (row_idx == 0)

    # ── Paragraph rendering ────────────────────────────────────────────────────

    def _render_paragraph(self, blk: _Block, bold_fonts: set, doc) -> None:
        text    = blk.text
        size    = blk.size
        x       = blk.x0
        is_bold = blk.first_font in bold_fonts

        if size >= _SIZE_H1:
            doc.add_paragraph(text, style='Heading 1')
            return

        if size >= _SIZE_H2:
            doc.add_paragraph(text, style='Heading 2')
            return

        if abs(x - _QUOTE_X) <= _X_TOL:
            p = doc.add_paragraph(style='Quote')
            p.add_run(text)
            return

        if abs(x - _BULLET_X) <= _X_TOL:
            p = doc.add_paragraph(style='List Bullet')
            self._add_labeled_run(p, text)
            return

        if abs(x - 47) <= _X_TOL and text and text[0].isdigit() and len(text) > 2 and text[1] == '.':
            p = doc.add_paragraph(style='List Number')
            self._add_labeled_run(p, text[2:].strip())
            return

        if is_bold and abs(x - _MAIN_X) <= _X_TOL:
            doc.add_paragraph(text, style='Heading 3')
            return

        doc.add_paragraph(text)

    def _add_labeled_run(self, para, text: str) -> None:
        """Bold the 'Label:' prefix of a bullet item if present."""
        if ':' in text:
            label, _, rest = text.partition(':')
            if len(label) <= 35 and '\n' not in label:
                para.add_run(label + ':').bold = True
                if rest.strip():
                    para.add_run(' ' + rest.strip())
                return
        para.add_run(text)


# ── Public helpers ─────────────────────────────────────────────────────────────

def parse_page_ranges(pages_spec: str, total_pages: int) -> list:
    """Parse '1-5,7,10-12' (1-based) into a sorted list of 0-based indices."""
    pages: set = set()
    for part in pages_spec.split(','):
        part = part.strip()
        if '-' in part:
            start_s, end_s = part.split('-', 1)
            for p in range(int(start_s.strip()), int(end_s.strip()) + 1):
                if 1 <= p <= total_pages:
                    pages.add(p - 1)
        else:
            p = int(part)
            if 1 <= p <= total_pages:
                pages.add(p - 1)
    return sorted(pages)
