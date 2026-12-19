"""Markdown to PDF converter using markdown + xhtml2pdf."""

import html as _html_module
import logging
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ── Page geometry (A4, points) ─────────────────────────────────────────────────
_A4_W        = 595
_A4_H        = 842
_MARGIN_LR   = 57          # 2 cm
_MARGIN_TB   = 57          # 2 cm  (no header/footer)
_MARGIN_TB_HF = 85         # ~3 cm (with header or footer)
_FRAME_W     = _A4_W - 2 * _MARGIN_LR   # 481 pt
_HF_H        = 35          # bar height
_HF_EDGE     = 14          # gap between page edge and bar


# ── Style CSS ──────────────────────────────────────────────────────────────────

_BASE_CSS = """
table { border-collapse: collapse; width: 100%; margin: 8pt 0; font-size: 10pt; }
th, td { border: 1pt solid #ccc; padding: 4pt 8pt; text-align: left; }
ul, ol { padding-left: 20pt; margin: 6pt 0; }
li { margin: 2pt 0; page-break-inside: avoid; }
a { color: inherit; text-decoration: underline; }
.chapter-break { page-break-before: always; }
h1, h2, h3, h4, h5, h6 { page-break-after: avoid; }
blockquote { page-break-inside: avoid; }
.toc-page ul { list-style: none; padding-left: 0; }
.toc-page li { margin: 3pt 0; }
.toc-page .toc-h3 { padding-left: 16pt; }
.toc-page .toc-h4 { padding-left: 32pt; font-size: 9pt; }
.hf-table { width: 100%; font-size: 8pt; }
.hf-table td { border: none; padding: 0; }
"""

_STYLE_CLASSIC = _BASE_CSS + """
body { font-family: Helvetica, Arial, sans-serif; font-size: 11pt; line-height: 1.6; color: #222; }
h1 { font-size: 20pt; margin-top: 18pt; margin-bottom: 6pt; }
h2 { font-size: 16pt; margin-top: 14pt; margin-bottom: 4pt; }
h3 { font-size: 13pt; margin-top: 10pt; margin-bottom: 4pt; }
h4, h5, h6 { font-size: 11pt; margin-top: 8pt; margin-bottom: 2pt; }
p { margin: 6pt 0; color: #222; orphans: 2; widows: 2; }
li { color: #222; }
code { font-family: Courier, monospace; font-size: 9pt; padding: 1pt 3pt; }
pre { border-left: 3pt solid #ccc; padding: 8pt 12pt; font-size: 9pt; white-space: pre; }
pre code { padding: 0; }
blockquote { border-left: 3pt solid #aaa; margin: 8pt 0; padding: 4pt 12pt; color: #555; }
th { background: #f0f0f0; font-weight: bold; }
hr { color: #ccc; }
hr.section-sep { color: #bbb; margin-top: 14pt; margin-bottom: 0; }
.title-page { text-align: center; margin-top: 200pt; }
.title-page h1 { font-size: 28pt; margin-bottom: 10pt; }
.title-page .doc-date { font-size: 10pt; color: #666; margin-top: 8pt; }
.toc-page h2 { font-size: 16pt; margin-bottom: 12pt; }
.toc-page .toc-h2 { font-weight: bold; }
.hf-table { color: #666; }
"""

_STYLE_EDITORIAL = _BASE_CSS + """
body { font-family: Georgia, serif; font-size: 11pt; line-height: 1.75; color: #1a1a1a; }
h1 { font-family: Helvetica, Arial, sans-serif; font-size: 24pt; color: #1a3a5c; margin-top: 20pt; margin-bottom: 8pt; }
h2 { font-family: Helvetica, Arial, sans-serif; font-size: 18pt; color: #1a3a5c; margin-top: 16pt; margin-bottom: 6pt; }
h3 { font-family: Helvetica, Arial, sans-serif; font-size: 14pt; color: #2a5a8c; margin-top: 12pt; margin-bottom: 4pt; }
h4, h5, h6 { font-family: Helvetica, Arial, sans-serif; font-size: 11pt; color: #2a5a8c; margin-top: 8pt; margin-bottom: 2pt; }
p { margin: 8pt 0; color: #1a1a1a; orphans: 2; widows: 2; }
li { color: #1a1a1a; }
code { font-family: Courier, monospace; font-size: 9pt; padding: 1pt 4pt; }
pre { border-left: 4pt solid #1a3a5c; padding: 8pt 12pt; font-size: 9pt; white-space: pre; }
pre code { padding: 0; }
blockquote { border-left: 4pt solid #1a3a5c; margin: 10pt 0; padding: 6pt 14pt; color: #444; font-style: italic; }
th { background: #1a3a5c; color: white; font-family: Helvetica, Arial, sans-serif; font-weight: bold; }
hr { color: #bbb; }
hr.section-sep { color: #1a3a5c; margin-top: 16pt; margin-bottom: 0; }
.title-page { text-align: center; margin-top: 180pt; }
.title-page h1 { font-family: Helvetica, Arial, sans-serif; font-size: 32pt; color: #1a3a5c; margin-bottom: 14pt; }
.title-page .doc-date { font-family: Helvetica, Arial, sans-serif; font-size: 11pt; color: #555; margin-top: 10pt; }
.toc-page h2 { font-family: Helvetica, Arial, sans-serif; font-size: 18pt; color: #1a3a5c; margin-bottom: 14pt; }
.toc-page .toc-h2 { font-family: Helvetica, Arial, sans-serif; font-weight: bold; color: #1a3a5c; }
.toc-page .toc-h3 { color: #2a5a8c; }
.hf-table { font-family: Helvetica, Arial, sans-serif; color: #555; }
"""

_STYLE_TECHNICAL = _BASE_CSS + """
body { font-family: Courier, monospace; font-size: 10pt; line-height: 1.5; color: #111; }
h1 { font-family: Helvetica, Arial, sans-serif; font-size: 16pt; margin-top: 16pt; margin-bottom: 6pt; }
h2 { font-family: Helvetica, Arial, sans-serif; font-size: 13pt; margin-top: 12pt; margin-bottom: 4pt; }
h3 { font-family: Helvetica, Arial, sans-serif; font-size: 11pt; margin-top: 10pt; margin-bottom: 4pt; }
h4, h5, h6 { font-family: Helvetica, Arial, sans-serif; font-size: 10pt; margin-top: 8pt; margin-bottom: 2pt; }
p { margin: 5pt 0; color: #111; orphans: 2; widows: 2; }
li { color: #111; }
code { font-family: Courier, monospace; font-size: 9pt; padding: 1pt 3pt; }
pre { border: 1pt solid #ccc; padding: 6pt 10pt; font-size: 9pt; white-space: pre; }
pre code { border: none; padding: 0; }
blockquote { border-left: 3pt solid #666; margin: 6pt 0; padding: 4pt 12pt; color: #444; }
th { background: #333; color: white; font-family: Helvetica, Arial, sans-serif; font-size: 9pt; font-weight: bold; }
hr { color: #999; }
hr.section-sep { color: #888; margin-top: 12pt; margin-bottom: 0; }
.title-page { margin-top: 160pt; }
.title-page h1 { font-family: Helvetica, Arial, sans-serif; font-size: 20pt; margin-bottom: 10pt; }
.title-page .doc-date { font-size: 10pt; color: #555; margin-top: 6pt; }
.toc-page h2 { font-family: Helvetica, Arial, sans-serif; font-size: 13pt; margin-bottom: 12pt; }
.toc-page .toc-h2 { font-family: Helvetica, Arial, sans-serif; font-weight: bold; }
.hf-table { color: #555; }
"""

_STYLES = {
    'classic':   _STYLE_CLASSIC,
    'editorial': _STYLE_EDITORIAL,
    'technical': _STYLE_TECHNICAL,
}

# ── Pre-block auto-sizing ──────────────────────────────────────────────────────
# Courier is a fixed-width font: each character is 0.6× the font size in points.
# Pre blocks have 12pt left+right padding, so usable text width is _FRAME_W - 24.
_PRE_CHAR_RATIO   = 0.6
_PRE_FONT_DEFAULT = 9.0
_PRE_FONT_MIN     = 6.0
_PRE_CONTENT_W    = _FRAME_W - 24   # 457 pt


def _autosize_pre_blocks(html_body: str) -> str:
    """Shrink wide <pre> blocks so they fit the page without wrapping."""
    def _resize(m: re.Match) -> str:
        attrs   = m.group(1)
        content = m.group(2)

        text    = re.sub(r'<[^>]+>', '', content)
        max_len = max((len(ln) for ln in text.splitlines()), default=0)
        if max_len == 0:
            return m.group(0)

        needed = _PRE_CONTENT_W / (max_len * _PRE_CHAR_RATIO)
        font   = round(max(_PRE_FONT_MIN, min(_PRE_FONT_DEFAULT, needed)), 1)

        if font >= _PRE_FONT_DEFAULT:
            return m.group(0)

        return f'<pre{attrs} style="font-size:{font}pt; white-space:pre;">{content}</pre>'

    return re.sub(r'<pre([^>]*)>(.*?)</pre>', _resize, html_body, flags=re.DOTALL)


# ── Options ────────────────────────────────────────────────────────────────────

@dataclass
class ConversionOptions:
    css: Optional[str] = None
    style: str = 'classic'
    header: Optional[str] = None
    footer: Optional[str] = None
    include_toc: bool = False
    include_section_separator: bool = False
    include_title_page: bool = True
    chapter_page_break: bool = False


# ── Helpers ────────────────────────────────────────────────────────────────────

def _esc(text: str) -> str:
    return _html_module.escape(text)


def _parse_bar(spec: str) -> dict:
    """Parse 'pageno:right,title:center' → {left: ..., center: ..., right: ...}"""
    slots: dict = {'left': '', 'center': '', 'right': ''}
    for part in spec.split(','):
        part = part.strip()
        if ':' not in part:
            continue
        token, _, pos = part.partition(':')
        pos = pos.strip().lower()
        if pos in slots:
            slots[pos] = token.strip()
    return slots


def _slot_content(token: str, title: str) -> str:
    if token == 'pageno':
        return '<pdf:pagenumber/>&nbsp;/&nbsp;<pdf:pagecount/>'
    if token == 'title':
        return _esc(title)
    if token == 'confidential':
        return 'CONFIDENTIAL'
    return _esc(token)


def _bar_table(slots: dict, title: str) -> str:
    """3-column table for a header or footer bar."""
    cells = ''.join(
        f'<td style="text-align:{align}">'
        + (_slot_content(slots[pos], title) if slots[pos] else '&nbsp;')
        + '</td>'
        for pos, align in (('left', 'left'), ('center', 'center'), ('right', 'right'))
    )
    return f'<table class="hf-table"><tr>{cells}</tr></table>'


def _extract_title(md_text: str) -> str:
    m = re.search(r'^#\s+(.+)', md_text, re.MULTILINE)
    return m.group(1).strip() if m else 'Document'


def _strip_first_h1(html_body: str) -> str:
    return re.sub(r'<h1[^>]*>.*?</h1>', '', html_body, count=1, flags=re.DOTALL)


def _add_section_separators(html_body: str) -> str:
    first = [True]
    def _repl(m: re.Match) -> str:
        if first[0]:
            first[0] = False
            return m.group(0)
        return '<hr class="section-sep"/>' + m.group(0)
    return re.sub(r'<h2[\s>]', _repl, html_body)


def _add_chapter_page_breaks(html_body: str) -> str:
    first = [True]
    def _repl(m: re.Match) -> str:
        attrs = m.group(1)
        if first[0]:
            first[0] = False
            return m.group(0)
        return f'<h2 class="chapter-break"{attrs}>'
    return re.sub(r'<h2([^>]*)>', _repl, html_body)


# Bullet-like Unicode characters used as inline list separators
_INLINE_LIST_SEP = re.compile(r'\s*-\s+[■●▪•▸►◆▶]\s*')


def _split_inline_lists(html_body: str) -> str:
    """Convert paragraphs like 'Label. - ■ Item 1. - ■ Item 2.' into real <ul> lists.

    Markdown renders inline-separated lists as one big paragraph.  When a <p>
    contains 2+ occurrences of '- [bullet-char]', split it: the text before the
    first separator becomes a lead-in paragraph, and each subsequent chunk becomes
    a <li>.
    """
    def _process(m: re.Match) -> str:
        open_tag, content, close_tag = m.group(1), m.group(2), m.group(3)

        parts = _INLINE_LIST_SEP.split(content)
        if len(parts) < 3:   # need at least 2 items to be worth splitting
            return m.group(0)

        label = parts[0].strip()
        items = [p.strip() for p in parts[1:] if p.strip()]

        result = f'<p>{label}</p>\n' if label else ''
        result += '<ul>\n'
        for item in items:
            result += f'  <li>{item}</li>\n'
        result += '</ul>'
        return result

    return re.sub(r'(<p[^>]*>)(.*?)(</p>)', _process, html_body, flags=re.DOTALL)


_DECO_BULLET_RE = re.compile(r'[■●▪▸►◆▶]')


def _scale_decorative_bullets(html_body: str) -> str:
    """Shrink decorative Unicode bullet characters to 75% size, skipping <pre> blocks."""
    parts = re.split(r'(<pre[^>]*>.*?</pre>)', html_body, flags=re.DOTALL)
    for i in range(0, len(parts), 2):   # even indices are outside <pre>
        parts[i] = _DECO_BULLET_RE.sub(
            r'<span style="font-size:0.75em;">\g<0></span>', parts[i]
        )
    return ''.join(parts)


def _build_toc_html(toc_tokens: list) -> str:
    if not toc_tokens:
        return '<p><em>No sections found.</em></p>'
    lines = ['<ul>']
    def _render(items: list) -> None:
        for item in items:
            lvl  = item.get('level', 2)
            name = _esc(item.get('name', ''))
            lines.append(f'<li class="toc-h{lvl}">{name}</li>')
            if item.get('children'):
                _render(item['children'])
    _render(toc_tokens)
    lines.append('</ul>')
    return '\n'.join(lines)


def _build_page_css(has_header: bool, has_footer: bool) -> str:
    mt = _MARGIN_TB_HF if has_header else _MARGIN_TB
    mb = _MARGIN_TB_HF if has_footer else _MARGIN_TB

    frame_css = ''
    if has_header:
        frame_css += (
            f'    @frame header_frame {{\n'
            f'        -pdf-frame-content: _hdr_;\n'
            f'        top: {_HF_EDGE}pt; left: {_MARGIN_LR}pt;'
            f' width: {_FRAME_W}pt; height: {_HF_H}pt;\n'
            f'    }}\n'
        )
    if has_footer:
        footer_top = _A4_H - _HF_EDGE - _HF_H
        frame_css += (
            f'    @frame footer_frame {{\n'
            f'        -pdf-frame-content: _ftr_;\n'
            f'        top: {footer_top}pt; left: {_MARGIN_LR}pt;'
            f' width: {_FRAME_W}pt; height: {_HF_H}pt;\n'
            f'    }}\n'
        )

    return (
        f'@page {{\n'
        f'    margin: {mt}pt {_MARGIN_LR}pt {mb}pt {_MARGIN_LR}pt;\n'
        + frame_css
        + '}\n'
    )


def _relative_to(base: Path):
    """xhtml2pdf link_callback: images and links resolve against the .md file's folder."""
    def _resolve(uri: str, rel: str = '') -> str:
        if re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:', uri) and not re.match(r'^[a-zA-Z]:[\\/]', uri):
            return uri
        candidate = base / uri
        return str(candidate) if candidate.exists() else uri
    return _resolve


def _policy_for(base: Path):
    """Local reads confined to the .md file's folder, not the working directory."""
    from xhtml2pdf.config.resources import ResourceAccessPolicy
    return ResourceAccessPolicy(base_dir=base)


# ── Converter ──────────────────────────────────────────────────────────────────

class MDToPdfConverter:
    """Convert Markdown files to PDF."""

    def convert(
        self,
        md_path: Path,
        output_path: Path,
        options: Optional[ConversionOptions] = None,
    ) -> Path:
        try:
            import markdown as _md
        except ImportError:
            raise ImportError("markdown is required. Install it with: pip install markdown")
        try:
            from xhtml2pdf import pisa
        except ImportError:
            raise ImportError("xhtml2pdf is required. Install it with: pip install xhtml2pdf")

        if options is None:
            options = ConversionOptions()

        output_path.parent.mkdir(parents=True, exist_ok=True)

        md_text  = md_path.read_text(encoding='utf-8')
        title    = _extract_title(md_text)
        doc_date = date.today().strftime('%B %d, %Y')

        md_proc   = _md.Markdown(extensions=['tables', 'fenced_code', 'toc'])
        html_body = md_proc.convert(md_text)
        toc_tokens = getattr(md_proc, 'toc_tokens', [])

        if options.chapter_page_break:
            html_body = _add_chapter_page_breaks(html_body)

        if options.include_section_separator:
            html_body = _add_section_separators(html_body)

        html_body = _split_inline_lists(html_body)
        html_body = _autosize_pre_blocks(html_body)
        html_body = _scale_decorative_bullets(html_body)

        style_css = options.css if options.css else _STYLES.get(options.style, _STYLE_CLASSIC)
        page_css  = _build_page_css(bool(options.header), bool(options.footer))

        hdr_div = ftr_div = ''
        if options.header:
            slots   = _parse_bar(options.header)
            hdr_div = f'<div id="_hdr_">{_bar_table(slots, title)}</div>'
        if options.footer:
            slots   = _parse_bar(options.footer)
            ftr_div = f'<div id="_ftr_">{_bar_table(slots, title)}</div>'

        title_html = ''
        if options.include_title_page:
            html_body  = _strip_first_h1(html_body)
            title_html = (
                f'<div class="title-page">\n'
                f'  <h1>{_esc(title)}</h1>\n'
                f'  <p class="doc-date">{doc_date}</p>\n'
                f'</div>\n'
                f'<pdf:nextpage />\n'
            )

        toc_html = ''
        if options.include_toc:
            toc_html = (
                f'<div class="toc-page">\n'
                f'  <h2>Table of Contents</h2>\n'
                f'  {_build_toc_html(toc_tokens)}\n'
                f'</div>\n'
                f'<pdf:nextpage />\n'
            )

        full_html = (
            '<!DOCTYPE html>\n<html>\n<head>\n  <meta charset="utf-8">\n  <style>\n'
            + page_css + '\n' + style_css
            + '\n  </style>\n</head>\n<body>\n'
            + hdr_div + '\n'
            + ftr_div + '\n'
            + title_html
            + toc_html
            + html_body
            + '\n</body>\n</html>'
        )

        with output_path.open('wb') as f:
            result = pisa.CreatePDF(full_html.encode('utf-8'), dest=f, encoding='utf-8',
                                    link_callback=_relative_to(md_path.parent),
                                    resource_policy=_policy_for(md_path.parent))

        if result.err:
            raise RuntimeError(f"PDF generation failed with {result.err} error(s)")

        logger.info(f"Converted: {md_path.name} → {output_path.name}")
        return output_path
