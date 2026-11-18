"""PDF reports: turning an answer into the printed page, the "Save as PDF" endpoint, and Deep mode's PDF step."""
import io
import uuid

import pytest
from pypdf import PdfReader

from app import graph as graph_module
from app.assistant import reports, skills
from app.schemas import Plan
from app.tooling import Call, NonRetryableToolError
from app.worker import Worker
from conftest import events

SOURCES = [{"title": "Notion pricing", "url": "https://notion.example/pricing"},
           {"title": "Handbook", "url": "/api/v1/chats/x/documents/y/file#page=3", "detail": "Page 3"}]


def test_the_answer_becomes_safe_html_with_linked_citations():
    html = reports.body_html("Free [1], see [2][9].\n\n`a[1]` <script>alert(1)</script> [x](javascript:alert(1))\n\n"
                             "| A | B |\n|---|---|\n| 1 | 2 |", SOURCES)
    assert '<a class="cite" href="#source-1">[1]</a>' in html and '<a class="cite" href="#source-2">[2]</a>' in html
    assert "[9]" in html and "<code>a[1]</code>" in html  # a number with no source, and code, stay as they are
    assert "&lt;script&gt;" in html and "<script>" not in html  # raw HTML is shown as text
    assert 'href="javascript' not in html  # and a javascript: link stays plain text
    assert "<table>" in html
    sources = reports.sources_html(SOURCES)
    assert 'id="source-2"' in sources and "(Page 3)" in sources and 'href="/api' not in sources  # only web links


@pytest.fixture
def printer(monkeypatch):
    """Stands in for Chromium: records each print and returns a one-page PDF-looking file."""
    printed = []

    def render(title, answer, sources):
        printed.append((title, answer, sources))
        return b"%PDF-1.4 " + title.encode()
    monkeypatch.setattr(reports, "render", render)
    return printed


def test_any_reply_saves_as_a_pdf_once_and_only_for_its_owner(people, model, printer):
    alice, bob = people
    chat = alice.post("/api/v1/chats").json()
    model["script"] = ["The answer [1]."]
    events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "What   is\nNotion?"}))
    user, reply = alice.get(f"/api/v1/chats/{chat['id']}").json()["messages"]
    url = f"/api/v1/chats/{chat['id']}/messages/{reply['id']}/pdf"
    shown = alice.get(url)
    assert shown.status_code == 200 and shown.headers["content-type"] == "application/pdf"
    assert shown.headers["content-disposition"].startswith("inline") and shown.content == b"%PDF-1.4 What is Notion?"
    saved = alice.get(url, params={"download": True})
    assert saved.headers["content-disposition"] == "attachment; filename*=utf-8''What%20is%20Notion.pdf"
    assert printer == [("What is Notion?", "The answer [1].", [])]  # printed once, then kept
    assert bob.get(url).status_code == 404
    assert alice.get(f"/api/v1/chats/{chat['id']}/messages/{user['id']}/pdf").status_code == 404  # not a reply
    alice.delete(f"/api/v1/chats/{chat['id']}")
    assert not (reports.REPORTS / chat["id"]).exists()


def test_the_pdf_step_comes_with_the_deep_answer(people, model, printer, monkeypatch):
    from test_deep_mode import confirm
    from app.assistant import search_agent
    from app.assistant.base import Event

    def plan(goal, tools, requirements, conversation=""):
        return Plan.model_validate({"summary": "Research, write, print", "steps": [
            {"id": "s1", "purpose": "Search", "tool": "assistant.search", "args": {"question": "Notion price"}},
            {"id": "s2", "purpose": "Write", "tool": "assistant.write", "args": {}, "depends_on": ["s1"]},
            {"id": "s3", "purpose": "Print", "tool": "assistant.pdf", "args": {"title": "Notion pricing"},
             "depends_on": ["s2"]}]})

    def search(history, question, chat_id):
        yield Event("sources", {"sources": SOURCES[:1]})
        yield "groq:test", "Free [1]."
    monkeypatch.setattr(graph_module, "call_llm", plan)
    monkeypatch.setattr(search_agent, "reply", search)
    monkeypatch.setattr(skills, "stream_chain", lambda messages: iter([("groq:test", "Notion is free [1].")]))
    monkeypatch.setattr(reports, "page_count", lambda data: 2)
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    got = events(alice.post(f"/api/v1/chats/{chat['id']}/messages",
                            json={"content": "What does Notion cost? Give me a PDF report", "agent": "deep"}))
    run_id = got[-1][1]["message"]["run_id"]
    Worker().tick(uuid.UUID(run_id))
    confirm(alice, run_id)
    Worker().tick(uuid.UUID(run_id))
    message = alice.get(f"/api/v1/chats/{chat['id']}").json()["messages"][-1]
    assert message["report"] == {"title": "Notion pricing", "pages": 2} and message["content"] == "Notion is free [1]."
    assert [(title, answer, [s["url"] for s in sources]) for title, answer, sources in printer] == [
        ("Notion pricing", "Notion is free [1].", [SOURCES[0]["url"]])]
    opened = alice.get(f"/api/v1/chats/{chat['id']}/messages/{message['id']}/pdf")
    assert opened.content == b"%PDF-1.4 Notion pricing" and len(printer) == 1  # the step's print is the one served


def test_the_pdf_step_needs_an_answer_before_it():
    with pytest.raises(NonRetryableToolError, match="needs the write-up"):
        skills.pdf(skills.PdfArgs(title="Report"), Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(), input={}))


def chromium_missing():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return False
    except Exception:
        return True


@pytest.mark.skipif(chromium_missing(), reason="Playwright's Chromium isn't installed")
def test_chromium_prints_a_real_report():
    data = reports.render("Notion or Obsidian", "## Verdict\n\nNotion [1].\n\n" + "More detail. " * 600, SOURCES)
    pages = PdfReader(io.BytesIO(data)).pages
    text = "".join(page.extract_text() for page in pages)
    assert len(pages) >= 2 and "Notion or Obsidian" in text and "Sources" in text and "Page 3" in text
    assert f"1 / {len(pages)}" in text  # the page-number footer
