"""The list of assistant agents and the router that picks one."""
from app.assistant import chat_agent, registry
from app.assistant.base import Agent


def test_agents_list_and_router(people, monkeypatch):
    assert [a["id"] for a in people[0].get("/api/v1/agents").json()] == ["chat", "search", "code", "docs", "analyst", "deep"]
    monkeypatch.setattr(registry, "AGENTS", {"chat": registry.AGENTS["chat"]})
    assert registry.route("anything", "auto") == "chat"  # one agent: no routing call
    two = {**registry.AGENTS, "code": Agent("code", "Code", "Writes and runs code.", chat_agent.reply)}
    monkeypatch.setattr(registry, "AGENTS", two)
    picked = {}

    def ask(schema, system, human):
        picked.update(system=system)
        return schema(agent="code")
    monkeypatch.setattr(registry, "ask_llm", ask)
    assert registry.route("write a script", "auto") == "code"
    assert "`code`: Writes and runs code." in picked["system"]
    assert registry.route("write a script", "chat") == "chat"  # the user's pick wins
    monkeypatch.setattr(registry, "ask_llm", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    assert registry.route("write a script", "auto") == "chat"  # a failed routing call doesn't fail the message
