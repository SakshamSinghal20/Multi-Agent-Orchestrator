"""Conversations and sending messages, against the real API and database; the model is faked (conftest.model)."""
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.assistant import chats
from app.main import app
from conftest import events


def test_message_streams_tokens_and_saves_both_turns(people, model):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    response = alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "Say   hello\nplease", "agent": "auto"})
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    got = events(response)
    assert [name for name, _ in got] == ["start", "token", "token", "done"]
    assert got[0][1]["agent"] == "chat" and got[0][1]["user_message"]["content"] == "Say   hello\nplease"
    assert "".join(data["text"] for name, data in got if name == "token") == "Hello, world"
    saved = got[-1][1]["message"]
    assert saved["content"] == "Hello, world" and saved["status"] == "complete" and saved["model"] == "groq:test"

    loaded = alice.get(f"/api/v1/chats/{chat['id']}").json()
    assert loaded["title"] == "Say hello please"  # the first message names the chat
    assert [(m["role"], m["content"]) for m in loaded["messages"]] == [("user", "Say   hello\nplease"),
                                                                      ("assistant", "Hello, world")]
    assert isinstance(model["messages"][0], SystemMessage) and "Today is" in model["messages"][0].content


def test_follow_ups_carry_earlier_turns_and_keep_the_title(people, model):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "My name is Asha"})
    alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "What is my name?"})
    sent = model["messages"]
    assert [type(m) for m in sent[1:]] == [HumanMessage, AIMessage, HumanMessage]
    assert sent[1].content == "My name is Asha" and sent[-1].content == "What is my name?"
    assert alice.get(f"/api/v1/chats/{chat['id']}").json()["title"] == "My name is Asha"


def test_history_keeps_the_newest_turns_that_fit(people, model, monkeypatch):
    monkeypatch.setattr(chats, "HISTORY_CHARS", 30)
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    for text in ("first message here", "second message", "third"):
        alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": text})
    contents = [m.content for m in model["messages"][1:-1]]
    assert contents == ["second message", "Hello, world"]  # 26 of 30 characters; older turns fall away first


def test_a_reply_that_breaks_mid_stream_is_saved_as_partial(people, model):
    alice = people[0]
    model["script"] = ["Half an ans", RuntimeError("Error code: 429 - rate limit reached")]
    chat = alice.post("/api/v1/chats").json()
    got = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "Explain"}))
    assert got[-1][0] == "error" and "rate-limited" in got[-1][1]["error"]
    assert got[-1][1]["message"]["status"] == "partial" and got[-1][1]["message"]["content"] == "Half an ans"

    model["script"] = [RuntimeError("boom at db.internal:5432 key=sk-123")]
    failed = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "Again"}))[-1][1]
    reason = "The assistant couldn't reply (RuntimeError). Try again."  # the kind of failure, never its message
    assert failed["message"]["status"] == "failed" and failed["error"] == failed["message"]["error"] == reason
    saved = alice.get(f"/api/v1/chats/{chat['id']}").json()["messages"]
    assert [m["error"] for m in saved if m["role"] == "assistant"] == [got[-1][1]["error"], reason]  # kept for a reload
    ReadTimeout = type("ReadTimeout", (Exception,), {})
    model["script"] = [ReadTimeout("read timed out")]
    timed_out = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "Slow"}))[-1][1]
    assert timed_out["error"] == "The model took too long to answer. Try again."
    model["script"] = [type("ConnectError", (Exception,), {})("[Errno 61] Connection refused")]
    unreachable = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "Hello?"}))[-1][1]
    assert unreachable["error"] == "The assistant couldn't reach the model provider. Try again in a minute."
    model["script"] = ["ok"]
    alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "Once more"})
    assert "" not in [m.content for m in model["messages"]]  # an empty failed reply isn't sent as history


def test_chats_are_private_to_their_owner(people, model):
    alice, bob = people
    chat = alice.post("/api/v1/chats", json={"title": "Plans"}).json()
    assert [c["id"] for c in bob.get("/api/v1/chats").json()] == []
    for call in (lambda: bob.get(f"/api/v1/chats/{chat['id']}"),
                 lambda: bob.patch(f"/api/v1/chats/{chat['id']}", json={"title": "Mine"}),
                 lambda: bob.delete(f"/api/v1/chats/{chat['id']}"),
                 lambda: bob.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "hi"})):
        assert call().status_code == 404
    assert TestClient(app).get("/api/v1/chats").status_code == 401
    assert alice.get(f"/api/v1/chats/{chat['id']}").json()["title"] == "Plans"


def test_rename_list_order_and_delete(people, model):
    alice = people[0]
    first = alice.post("/api/v1/chats").json()
    second = alice.post("/api/v1/chats").json()
    alice.post(f"/api/v1/chats/{first['id']}/messages", json={"content": "bump"})
    assert [c["id"] for c in alice.get("/api/v1/chats").json()] == [first["id"], second["id"]]  # recent activity first
    assert alice.patch(f"/api/v1/chats/{second['id']}", json={"title": "  Renamed  "}).json()["title"] == "Renamed"
    assert alice.delete(f"/api/v1/chats/{first['id']}").status_code == 204
    assert alice.get(f"/api/v1/chats/{first['id']}").status_code == 404


def test_message_validation_and_daily_limit(people, model, monkeypatch):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    url = f"/api/v1/chats/{chat['id']}/messages"
    assert alice.post(url, json={"content": "hi", "agent": "nope"}).status_code == 422
    assert alice.post(url, json={"content": "   "}).status_code == 422
    assert alice.post(url, json={"content": "x" * 8001}).status_code == 422
    monkeypatch.setenv("AUTH_DAILY_MESSAGE_LIMIT", "2")
    assert alice.post(url, json={"content": "one"}).status_code == 200
    assert alice.post(url, json={"content": "two"}).status_code == 200
    assert alice.post(url, json={"content": "three"}).status_code == 429
    alice.delete(f"/api/v1/chats/{chat['id']}")  # deleting the messages doesn't give the quota back
    fresh = alice.post("/api/v1/chats").json()
    assert alice.post(f"/api/v1/chats/{fresh['id']}/messages", json={"content": "four"}).status_code == 429

def test_project_research_context_is_shared_only_with_sibling_chats(people, model):
    from app.db import ChatMessage, SessionLocal
    import uuid

    alice = people[0]
    project = alice.post("/api/v1/projects", json={"name": "Transit", "instructions": "Use kilometres."}).json()
    chats = [alice.post("/api/v1/chats", json={"project_id": project["id"]}).json()["id"] for _ in range(2)]
    with SessionLocal() as db:
        db.add(ChatMessage(chat_id=uuid.UUID(chats[0]), role="assistant", agent="search", status="complete",
                           content="The coastal route is 45 km."))
        db.commit()
    def ask(chat_id):
        response = alice.post(f"/api/v1/chats/{chat_id}/messages", json={"content": "Which route?", "agent": "chat"})
        assert events(response)[-1][0] == "done"
        return "\n".join(m.content for m in model["messages"])

    shared = ask(chats[1])
    assert "Use kilometres." in shared and "coastal route" in shared
    personal = ask(alice.post("/api/v1/chats").json()["id"])
    assert "Use kilometres." not in personal and "coastal route" not in personal
