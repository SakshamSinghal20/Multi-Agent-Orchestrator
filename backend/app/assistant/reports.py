"""PDF reports: an answer printed as an A4 document with its sources, for "Save as PDF" and Deep mode's PDF step.

The answer's Markdown becomes HTML (raw HTML in it is shown as text, never run) and Chromium, which Playwright
already installs for the shopping team, prints it. The page has JavaScript off and every network request refused,
so nothing in an answer can run or fetch anything. Citations [n] link to a numbered Sources list at the end.
A finished answer never changes, so each message's PDF is printed once and kept in REPORTS_DIR as a cache.
"""
import html
import io
import os
import re
import shutil
import threading
import uuid
from datetime import date
from pathlib import Path

from markdown_it import MarkdownIt
from pypdf import PdfReader

REPORTS = Path(os.environ.get("REPORTS_DIR") or Path(__file__).resolve().parents[3] / "data" / "reports")
PRINTS = threading.BoundedSemaphore(2)  # each print starts a browser (~150 MB); at most two at once
CITATION = re.compile(r"\[(\d{1,2})\](?![(:])|【(\d{1,2})(?:†[^】]*)?】")
CODE = re.compile(r"(```[\s\S]*?(?:```|$)|`[^`\n]*`)")
MARKER = "⁣CITE{}⁣"  # survives Markdown untouched, then becomes the citation link

_markdown = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


def body_html(answer: str, sources: list[dict]) -> str:
    """The answer as HTML, its [n] linked to the Sources list (outside code only)."""
    def mark(match):
        n = int(match.group(1) or match.group(2))
        return MARKER.format(n) if 1 <= n <= len(sources) else match.group(0)
    marked = "".join(part if i % 2 else CITATION.sub(mark, part) for i, part in enumerate(CODE.split(answer)))
    rendered = _markdown.render(marked)
    return re.sub(MARKER.format(r"(\d+)"), lambda m: f'<a class="cite" href="#source-{m.group(1)}">[{m.group(1)}]</a>',
                  rendered)


def sources_html(sources: list[dict]) -> str:
    if not sources:
        return ""
    items = []
    for n, source in enumerate(sources, 1):
        title, url = html.escape(source.get("title") or "Source"), source.get("url") or ""
        detail = f" ({html.escape(source['detail'])})" if source.get("detail") else ""
        link = (f'<br><a href="{html.escape(url)}">{html.escape(url)}</a>' if url.startswith(("http://", "https://"))
                else "")
        items.append(f'<li id="source-{n}"><span class="title">{title}</span>{detail}{link}</li>')
    return f'<section class="sources"><h2>Sources</h2><ol>{"".join(items)}</ol></section>'


STYLE = """
@page { size: A4; margin: 22mm 20mm 20mm; }
* { box-sizing: border-box; }
body { margin: 0; color: #1b2420; font: 10.5pt/1.6 Charter, "Iowan Old Style", Georgia, "Liberation Serif", "DejaVu Serif", serif; }
h1, h2, h3, h4, th, .meta, .sources, .cite { font-family: "Helvetica Neue", Helvetica, Arial, "Liberation Sans", "DejaVu Sans", sans-serif; }
header { border-bottom: 2px solid #0e6b5f; padding-bottom: 10pt; margin-bottom: 18pt; }
h1 { font-size: 21pt; line-height: 1.2; margin: 0 0 6pt; letter-spacing: -0.01em; }
.meta { color: #5b6862; font-size: 9pt; margin: 0; }
h2 { font-size: 13.5pt; margin: 18pt 0 6pt; color: #0e6b5f; break-after: avoid; }
h3, h4 { font-size: 11pt; margin: 14pt 0 4pt; break-after: avoid; }
p, ul, ol { margin: 0 0 8pt; }
li { margin-bottom: 3pt; }
a { color: #0e6b5f; }
a.cite { text-decoration: none; font-size: 7.5pt; vertical-align: super; line-height: 0; margin-left: 1px; }
table { width: 100%; border-collapse: collapse; margin: 8pt 0 12pt; font-size: 9.5pt; break-inside: avoid; }
th, td { border: 1px solid #d3dad3; padding: 5pt 7pt; text-align: left; vertical-align: top; }
th { background: #e3eeea; font-size: 9pt; }
code { font: 9pt "SF Mono", Menlo, "DejaVu Sans Mono", monospace; background: #f3f6f2; padding: 0 3px; border-radius: 3px; }
pre { background: #f3f6f2; border: 1px solid #d3dad3; border-radius: 4px; padding: 8pt; white-space: pre-wrap; break-inside: avoid; }
pre code { background: none; padding: 0; }
blockquote { margin: 0 0 8pt; padding-left: 10pt; border-left: 3px solid #d3dad3; color: #5b6862; }
.sources { margin-top: 22pt; padding-top: 10pt; border-top: 1px solid #d3dad3; font-size: 8.5pt; color: #5b6862; }
.sources h2 { font-size: 11pt; color: #1b2420; margin-top: 0; }
.sources li { margin-bottom: 5pt; overflow-wrap: anywhere; }
.sources .title { color: #1b2420; font-weight: 600; }
"""


def document(title: str, answer: str, sources: list[dict]) -> str:
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>'
            f"<style>{STYLE}</style></head><body><header><h1>{html.escape(title)}</h1>"
            f'<p class="meta">{date.today().strftime("%d %B %Y")}</p></header>'
            f"<main>{body_html(answer, sources)}</main>{sources_html(sources)}</body></html>")


def render(title: str, answer: str, sources: list[dict]) -> bytes:
    from playwright.sync_api import sync_playwright  # imported here: only printing needs it
    footer = ('<div style="width:100%;font:8px Helvetica,Arial,sans-serif;color:#8a958f;padding:0 20mm;'
              f'display:flex;justify-content:space-between"><span>{html.escape(title[:90])}</span>'
              '<span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>')
    with PRINTS, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_context(java_script_enabled=False).new_page()
            page.route("**/*", lambda route: route.abort())  # nothing in the answer can fetch anything
            page.set_content(document(title, answer, sources), wait_until="load")
            return page.pdf(format="A4", print_background=True, display_header_footer=True,
                            header_template="<span></span>", footer_template=footer,
                            margin={"top": "22mm", "bottom": "20mm", "left": "20mm", "right": "20mm"})
        finally:
            browser.close()


def page_count(data: bytes) -> int:
    return len(PdfReader(io.BytesIO(data)).pages)


def path(chat_id: uuid.UUID, message_id: uuid.UUID) -> Path:
    return REPORTS / str(chat_id) / f"{message_id}.pdf"


def keep(chat_id: uuid.UUID, message_id: uuid.UUID, data: bytes) -> Path:
    target = path(chat_id, message_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def pdf_for(chat_id: uuid.UUID, message_id: uuid.UUID, title: str, answer: str, sources: list[dict]) -> Path:
    """The message's PDF, printed the first time it's asked for."""
    target = path(chat_id, message_id)
    return target if target.is_file() else keep(chat_id, message_id, render(title, answer, sources))


def remove_all(chat_id: uuid.UUID):
    """The PDFs of a deleted chat."""
    shutil.rmtree(REPORTS / str(chat_id), ignore_errors=True)


def filename(title: str) -> str:
    stem = re.sub(r"\s+", " ", re.sub(r"[^\w\- ]+", "", title)).strip()[:80]
    return f"{stem or 'Report'}.pdf"
