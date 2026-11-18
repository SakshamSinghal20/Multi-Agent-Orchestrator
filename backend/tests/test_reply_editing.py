"""A reply stays intact while its owner reviews and exports changes."""
import uuid
import json
from types import SimpleNamespace

from app.assistant import editing
from app.db import ChatMessage


def test_reply_revision_lifecycle(people, db, monkeypatch):
    alice, bob = people[:2]
    chat = alice.post("/api/v1/chats").json()
    original = "## Intro\nKeep this.\n\n## Details\n```md\n# Code\n```"
    message = ChatMessage(chat_id=uuid.UUID(chat["id"]), role="assistant", content=original, status="complete")
    db.add(message)
    db.commit()
    path = f"/api/v1/chats/{chat['id']}/messages/{message.id}/draft"
    assert bob.get(path).status_code == 404
    draft = alice.get(path).json()
    assert "".join(draft["sections"]) == original and len(draft["sections"]) == 2
    body = {"expected_version": 1, "section": 1, "instruction": "Shorten this"}
    monkeypatch.setattr(editing, "ask_llm", lambda *args: editing.Replacement(text="## Details\nShort."))
    result = alice.post(path + "/proposals", json=body).json()
    assert result["proposal"]["after"] == "## Details\nShort."
    assert alice.get(path + "/export").text == original
    assert alice.post(path + "/proposals", json=body).status_code == 409
    result = alice.post(path + "/decision", json={"decision": "reject", "expected_version": 2}).json()
    assert result["sections"] == draft["sections"] and result["history"][0]["decision"] == "reject"
    alice.post(path + "/proposals", json={**body, "expected_version": 3, "replacement": "    indented"})
    accepted = alice.post(path + "/decision", json={"decision": "accept", "expected_version": 4}).json()
    assert accepted["sections"] == [draft["sections"][0], "    indented"]
    assert alice.get(path).json() == accepted
    assert alice.get(path + "/export").text == "".join(accepted["sections"])
    assert bob.get(path + "/export").status_code == 404
    assert alice.get(f"/api/v1/chats/{chat['id']}").json()["messages"][0]["content"] == original


def test_highlighted_passage_uses_attached_source_excerpts(people, db, monkeypatch):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    message = ChatMessage(chat_id=uuid.UUID(chat["id"]), role="assistant", content="📝 Price unknown. See below.",
                          status="complete")
    db.add(message)
    db.commit()
    path = f"/api/v1/chats/{chat['id']}/messages/{message.id}/draft"
    request = {"expected_version": 1, "instruction": "Use only attached sources", "section": 0, "selection": [2, 16]}
    monkeypatch.setattr(editing.documents, "search", lambda *a: [])
    assert alice.post(path + "/proposals", json=request).status_code == 422
    doc = SimpleNamespace(id=uuid.uuid4(), filename="terms.pdf")
    chunk = SimpleNamespace(page=3, content="Price is 8 dollars.")
    monkeypatch.setattr(editing.documents, "search", lambda *a: [(doc, chunk)])
    def answer(schema, system, prompt):
        context = json.loads(prompt)
        assert context["selected_text"] == "Price unknown."
        assert context["source_excerpts"][0]["text"] == chunk.content
        return editing.Replacement(text="Price is $8 [1].")
    monkeypatch.setattr(editing, "ask_llm", answer)
    proposed = alice.post(path + "/proposals", json=request).json()["proposal"]
    assert proposed["after"] == "📝 Price is $8 [1]. See below."
    assert proposed["sources"][0]["url"].endswith(f"/{doc.id}/file#page=3")
    alice.post(path + "/decision", json={"decision": "accept", "expected_version": 2})
    assert "terms.pdf" in alice.get(path + "/export").text
