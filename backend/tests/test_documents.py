"""Documents for the Docs agent: reading PDFs, splitting them, the HTTP routes, and answering with page citations.
Embeddings are faked (shared words make passages close), so the model isn't downloaded."""
import hashlib
import math
import re

import pytest

from app.assistant import documents
from conftest import events


def make_pdf(pages: list[str]) -> bytes:
    """A minimal real PDF with one text page per item (an empty item makes a page without text)."""
    def escape(line):
        return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    n = len(pages)
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(n))}] /Count {n} >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        stream = "BT /F1 11 Tf 72 720 Td 14 TL " + " ".join(f"({escape(line)}) Tj T*" for line in text.split("\n") if line) + " ET"
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                       f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


def fake_vector(text):
    """Words hashed into 384 dimensions and normalised: texts sharing words are close."""
    vector = [0.0] * 384
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % 384] += 1
    norm = math.sqrt(sum(v * v for v in vector)) or 1
    return [v / norm for v in vector]


@pytest.fixture(autouse=True)
def fake_embeddings(monkeypatch):
    monkeypatch.setattr(documents, "embed", lambda texts: [fake_vector(t) for t in texts])
    monkeypatch.setattr(documents, "embed_query", fake_vector)


HANDBOOK = make_pdf([
    "Welcome to the Acme handbook.\nOffice hours are nine to five.",
    "",  # a blank page
    "Leave policy: every employee gets twenty four days of paid leave a year.\nUnused leave carries over.",
    "Expenses: travel claims are filed within thirty days with receipts.",
])


def test_read_pdf_keeps_page_numbers_and_skips_blank_pages():
    count, pages = documents.read_pdf(HANDBOOK)
    assert count == 4 and [n for n, _ in pages] == [1, 3, 4]
    assert "twenty four days of paid leave" in pages[1][1]


@pytest.mark.parametrize("data,message", [(b"hello", "isn't a PDF"), (make_pdf(["", ""]), "no text to read"),
                                          (b"%PDF-1.4 broken", "couldn't be read")])
def test_read_pdf_explains_what_it_cant_use(data, message):
    with pytest.raises(documents.DocumentError, match=message):
        documents.read_pdf(data)


def test_read_pdf_refuses_too_many_pages(monkeypatch):
    monkeypatch.setattr(documents, "MAX_PAGES", 2)
    with pytest.raises(documents.DocumentError, match="has 4 pages; the limit is 2"):
        documents.read_pdf(HANDBOOK)


def test_read_pdf_caps_text_and_time(monkeypatch):
    monkeypatch.setattr(documents, "MAX_TEXT_CHARS", 60)
    with pytest.raises(documents.DocumentError, match="more text than can be read"):
        documents.read_pdf(HANDBOOK)
    monkeypatch.setattr(documents, "MAX_TEXT_CHARS", 3_000_000)
    monkeypatch.setattr(documents, "READ_SECONDS", 0.001)  # less than the reading process needs to start
    with pytest.raises(documents.DocumentError, match="took too long"):
        documents.read_pdf(HANDBOOK)


def test_split_overlaps_passages_and_never_crosses_a_page():
    words = [f"w{i}" for i in range(400)]
    passages = documents.split([(1, " ".join(words)), (2, "short page")])
    assert [page for page, _ in passages] == [1, 1, 1, 2]
    first, second = passages[0][1].split(), passages[1][1].split()
    assert len(first) == documents.CHUNK_WORDS and first[-documents.OVERLAP_WORDS:] == second[:documents.OVERLAP_WORDS]
    assert passages[2][1].split()[-1] == "w399" and passages[3] == (2, "short page")
    assert documents.split([(1, "inter-\nnational trade")]) == [(1, "international trade")]


def attach(client, chat_id, data, name="handbook.pdf"):
    return client.post(f"/api/v1/chats/{chat_id}/documents", files={"file": (name, data, "application/pdf")})


def test_documents_api_attaches_lists_opens_and_removes(people):
    alice, bob = people
    chat = alice.post("/api/v1/chats").json()
    base = f"/api/v1/chats/{chat['id']}/documents"
    added = attach(alice, chat["id"], HANDBOOK)
    assert added.status_code == 201 and added.json()["filename"] == "handbook.pdf" and added.json()["pages"] == 4
    assert [d["id"] for d in alice.get(base).json()] == [added.json()["id"]]
    opened = alice.get(f"{base}/{added.json()['id']}/file")
    assert opened.content == HANDBOOK and opened.headers["content-type"] == "application/pdf"
    assert opened.headers["content-disposition"].startswith("inline")
    for call in (lambda: bob.get(base), lambda: attach(bob, chat["id"], HANDBOOK),
                 lambda: bob.get(f"{base}/{added.json()['id']}/file"), lambda: bob.delete(f"{base}/{added.json()['id']}")):
        assert call().status_code == 404
    assert alice.delete(f"{base}/{added.json()['id']}").status_code == 204
    assert alice.get(base).json() == [] and alice.get(f"{base}/{added.json()['id']}/file").status_code == 404


def test_documents_api_refuses_bad_files_and_enforces_limits(people, monkeypatch):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    bad = attach(alice, chat["id"], b"not a pdf", "notes.txt")
    assert bad.status_code == 422 and bad.json()["error"]["message"] == "That file isn't a PDF."
    monkeypatch.setattr(documents, "MAX_BYTES", 100)
    assert attach(alice, chat["id"], HANDBOOK).status_code == 413  # refused from its Content-Length
    monkeypatch.setattr(documents, "MAX_BYTES", 20_000_000)
    monkeypatch.setattr(documents, "MAX_DOCUMENTS", 1)
    assert attach(alice, chat["id"], HANDBOOK).status_code == 201
    second = attach(alice, chat["id"], make_pdf(["A different document."]))
    assert second.status_code == 422 and "can hold 1 documents" in second.json()["error"]["message"]


def test_the_same_pdf_is_indexed_once_per_chat(people, monkeypatch):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    embedded = []
    monkeypatch.setattr(documents, "embed", lambda texts: embedded.append(len(texts)) or [fake_vector(t) for t in texts])
    first = attach(alice, chat["id"], HANDBOOK)
    again = attach(alice, chat["id"], HANDBOOK, "renamed copy.pdf")
    assert (first.status_code, again.status_code) == (201, 200) and again.json() == first.json()
    assert len(embedded) == 1  # read and embedded once
    assert len(alice.get(f"/api/v1/chats/{chat['id']}/documents").json()) == 1
    other = alice.post("/api/v1/chats").json()  # another chat gets its own copy
    assert attach(alice, other["id"], HANDBOOK).status_code == 201


def test_deleting_the_chat_deletes_its_documents(people):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    attach(alice, chat["id"], HANDBOOK)
    folder = documents.DOCUMENTS / chat["id"]
    assert any(folder.iterdir())
    alice.delete(f"/api/v1/chats/{chat['id']}")
    assert not folder.exists()


def test_docs_agent_answers_from_the_closest_passages_with_page_links(people, model):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    document = attach(alice, chat["id"], HANDBOOK).json()
    model["script"] = ["You get 24 days [1]."]
    got = events(alice.post(f"/api/v1/chats/{chat['id']}/messages",
                            json={"content": "How many days of paid leave do employees get?", "agent": "docs"}))
    assert [name for name, _ in got] == ["start", "status", "sources", "token", "done"]
    assert got[1][1]["text"] == "Searching 1 document"
    first = got[2][1]["sources"][0]
    assert first == {"title": "handbook.pdf", "detail": "Page 3",
                     "url": f"/api/v1/chats/{chat['id']}/documents/{document['id']}/file#page=3"}
    question = model["messages"][-1].content
    assert question.startswith("Passages:\n\n[1] handbook.pdf, page 3\nLeave policy:")
    assert "handbook.pdf (4 pages)" in model["messages"][0].content  # the prompt names the attached documents
    assert got[-1][1]["message"]["sources"][0] == first

    model["script"] = ["Within 30 days [1]."]
    alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "And travel claims?", "agent": "docs"})
    assert model["messages"][-1].content.startswith("Passages:\n\n[1] handbook.pdf, page 4")


def test_docs_agent_needs_documents_and_the_router_only_offers_it_with_them(people, model):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    got = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "Summarise it", "agent": "docs"}))
    assert got[-1][0] == "error" and got[-1][1]["error"].startswith("There are no documents in this chat yet")

    from app.assistant import registry
    offered = []
    real_ask = registry.ask_llm
    registry.ask_llm = lambda schema, system, human: offered.append(system) or real_ask(schema, system, human)
    try:
        alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "hello"})
        attach(alice, chat["id"], HANDBOOK)
        alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "hello again"})
    finally:
        registry.ask_llm = real_ask
    assert "- `docs`:" not in offered[0] and "- `docs`:" in offered[1]  # offered only once a PDF is attached
    assert "Attached here: handbook.pdf (4 pages), which begins “Welcome to the Acme handbook. Office hours" in offered[1]

def test_project_documents_survive_chat_deletion_and_stay_private(people):
    alice, bob = people
    project = alice.post("/api/v1/projects", json={"name": "Handbook"}).json()
    payload = {"project_id": project["id"]}
    assert bob.post("/api/v1/chats", json=payload).status_code == 404
    assert bob.put("/api/v1/projects/" + project["id"], json={"name": "Other"}).status_code == 404
    assert bob.get("/api/v1/projects").json() == []
    first, second = [alice.post("/api/v1/chats", json=payload).json()["id"] for _ in range(2)]
    personal = alice.post("/api/v1/chats").json()["id"]
    url = f"/api/v1/chats/{first}/documents"
    data = {"file": ("handbook.pdf", HANDBOOK, "application/pdf")}
    uploaded = alice.post(url, files=data)
    assert uploaded.status_code == 201
    doc_id = uploaded.json()["id"]
    shared = f"/api/v1/chats/{second}/documents"
    assert alice.post(shared, files=data).status_code == 200
    assert alice.get(f"/api/v1/chats/{personal}/documents/{doc_id}/file").status_code == 404
    assert alice.delete(f"/api/v1/chats/{first}").status_code == 204
    assert alice.get(f"{shared}/{doc_id}/file").content == HANDBOOK
    assert alice.delete(f"{shared}/{doc_id}").status_code == 204
