"""Assistant chats against the real API and database; the model stream is faked."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app import agents, chats
from app.main import app


@pytest.fixture
def people(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "accounts")
    monkeypatch.setenv("AUTH_LOGIN_ATTEMPTS", "1000")
    clients = []
    for _ in range(2):
        client = TestClient(app, client=(f"203.0.113.{uuid.uuid4().int % 250}", 1), headers={"Origin": "http://testserver"})
        assert client.post("/api/v1/auth/signup", json={"email": f"u{uuid.uuid4().hex[:10]}@example.com",
                                                        "password": "correct horse battery"}).status_code == 201
        clients.append(client)
    return clients


@pytest.fixture
def model(monkeypatch):
    """Records what the chat agent sends and replies with the scripted tokens (an Exception item raises there)."""
    seen = {"script": ["Hello", ", world"]}

    def stream(messages):
        seen["messages"] = messages
        for item in seen["script"]:
            if isinstance(item, Exception):
                raise item
            yield "groq:test", item
    monkeypatch.setattr(chats, "stream_chain", stream)
    return seen


def events(response):
    out = []
    for block in response.text.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        out.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return out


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

    model["script"] = [RuntimeError("boom")]
    failed = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "Again"}))[-1][1]
    assert failed["message"]["status"] == "failed" and failed["error"] == "The assistant couldn't reply. Try again."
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


def test_agents_list_and_router(people, monkeypatch):
    assert people[0].get("/api/v1/agents").json() == [{"id": "chat", "label": "Chat",
                                                     "description": chats.AGENTS["chat"].description}]
    assert chats.route("anything", "auto") == "chat"  # one agent: no routing call
    two = {**chats.AGENTS, "code": chats.Agent("code", "Code", "Writes and runs code.", chats.chat_reply)}
    monkeypatch.setattr(chats, "AGENTS", two)
    picked = {}

    def ask(schema, system, human):
        picked.update(system=system)
        return schema(agent="code")
    monkeypatch.setattr(chats, "ask_llm", ask)
    assert chats.route("write a script", "auto") == "code"
    assert "`code`: Writes and runs code." in picked["system"]
    assert chats.route("write a script", "chat") == "chat"  # the user's pick wins
    monkeypatch.setattr(chats, "ask_llm", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    assert chats.route("write a script", "auto") == "chat"  # a failed routing call doesn't fail the message


def test_stream_chain_hands_over_only_before_the_first_token(monkeypatch):
    from dataclasses import replace
    behaviour = {}

    class Model:
        def __init__(self, name):
            self.name = name
        def stream(self, messages):
            for item in behaviour[self.name]:
                if isinstance(item, Exception):
                    raise item
                yield AIMessage(item)
    monkeypatch.setattr(agents, "settings", replace(agents.settings, llm_model="groq:a", llm_fallbacks=("groq:b",)))
    monkeypatch.setattr(agents, "chat_model", lambda name, last: Model(name))
    behaviour.update({"groq:a": [RuntimeError("429")], "groq:b": ["fine", ""]})
    assert list(agents.stream_chain([])) == [("groq:b", "fine")]
    behaviour.update({"groq:a": ["half", RuntimeError("dropped")]})
    with pytest.raises(RuntimeError, match="dropped"):
        list(agents.stream_chain([]))
