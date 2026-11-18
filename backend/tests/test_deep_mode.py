"""Deep mode: a chat message starts a planner run; the worker runs the assistant's skills; the answer lands in the
chat. The planner, the agents and the model are faked; the run goes through the real API, graph and worker."""
import uuid

import pytest
from sqlalchemy import select

from app import graph as graph_module
from app.assistant import deep_agent, search_agent, skills
from app.assistant.base import Event
from app.db import Chat, ChatMessage, Run
from app.schemas import Plan
from app.worker import Worker
from conftest import events

GOAL = "Compare the two cheapest note-taking apps and recommend one"


def two_searches_then_write(goal, tools, requirements, conversation=""):
    return Plan.model_validate({"summary": "Research both apps, then recommend one.", "steps": [
        {"id": "s1", "purpose": "Find app A's price", "tool": "assistant.search", "args": {"question": "App A price"}},
        {"id": "s2", "purpose": "Find app B's price", "tool": "assistant.search", "args": {"question": "App B price"}},
        {"id": "s3", "purpose": "Recommend one", "tool": "assistant.write", "args": {"instructions": "Be brief"},
         "depends_on": ["s1", "s2"]}]})


@pytest.fixture
def deep(monkeypatch):
    """Two searches that each cite their own [1] and [2], and a write-up that records what it was given."""
    seen = {"offered": []}

    def planner(goal, tools, requirements, conversation=""):
        seen["offered"].append(set(tools))
        seen["conversation"] = conversation
        return two_searches_then_write(goal, tools, requirements)

    def search(history, question, chat_id):
        letter = question[4]
        yield Event("sources", {"sources": [{"title": f"{letter} pricing", "url": f"https://{letter.lower()}.example/p"},
                                            {"title": f"{letter} review", "url": f"https://{letter.lower()}.example/r"}]})
        yield "groq:test", f"App {letter} costs $5 [1] and is well reviewed [2]."

    def write(messages):
        seen["write"] = messages[-1].content
        yield "groq:test", "Pick App A: it costs the same [1] and reviews better [2] than B [3]."
    monkeypatch.setattr(graph_module, "call_llm", planner)
    monkeypatch.setattr(graph_module, "RETRY_DELAY_SECONDS", 0)
    monkeypatch.setattr(search_agent, "reply", search)
    monkeypatch.setattr(skills, "stream_chain", write)
    return seen


def start(client, content=GOAL):
    chat = client.post("/api/v1/chats").json()
    got = events(client.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": content, "agent": "deep"}))
    return chat, got


def confirm(client, run_id):
    run = client.get(f"/api/v1/runs/{run_id}").json()
    return client.post(f"/api/v1/runs/{run_id}/decision", json={"decision": "confirm", "expected_version": run["state_version"]})


def test_a_deep_message_starts_a_run_linked_to_the_chat(people, model, deep, db):
    alice = people[0]
    chat, got = start(alice)
    assert [name for name, _ in got] == ["start", "run", "done"]
    message = got[-1][1]["message"]
    assert message["status"] == "running" and message["agent"] == "deep" and message["content"] == ""
    run = db.get(Run, uuid.UUID(message["run_id"]))
    assert run.goal == GOAL and run.status == "CREATED" and run.context["chat_id"] == chat["id"]
    assert run.owner == db.get(Chat, uuid.UUID(chat["id"])).owner  # the user who sent it, not the worker
    assert alice.get(f"/api/v1/runs/{run.id}").status_code == 200 and people[1].get(f"/api/v1/runs/{run.id}").status_code == 404


def test_the_answer_lands_in_the_chat_with_every_steps_sources(people, model, deep, db):
    alice = people[0]
    chat, got = start(alice)
    run_id = got[-1][1]["message"]["run_id"]
    assert Worker().tick(uuid.UUID(run_id))  # plans
    assert alice.get(f"/api/v1/runs/{run_id}").json()["status"] == "PLAN_READY"
    assert "assistant.docs" not in deep["offered"][0] and "assistant.write" in deep["offered"][0]  # no PDFs here
    assert confirm(alice, run_id).status_code == 200
    assert Worker().tick(uuid.UUID(run_id))  # runs the three steps
    assert alice.get(f"/api/v1/runs/{run_id}").json()["status"] == "COMPLETED"

    # The second search's [1] and [2] are the third and fourth sources in the write-up's list.
    assert "App A costs $5 [1] and is well reviewed [2]." in deep["write"]
    assert "App B costs $5 [3] and is well reviewed [4]." in deep["write"]
    assert "[3] B pricing" in deep["write"] and "How to write it: Be brief" in deep["write"]
    message = alice.get(f"/api/v1/chats/{chat['id']}").json()["messages"][-1]
    assert message["status"] == "complete" and message["content"].startswith("Pick App A")
    assert [s["title"] for s in message["sources"]] == ["A pricing", "A review", "B pricing", "B review"]

    alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "Why A?", "agent": "chat"})
    assert any("Pick App A" in m.content for m in model["messages"])  # the answer is part of the conversation now


def test_follow_up_goals_carry_the_conversation(people, model, deep):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "I take notes on an iPad", "agent": "chat"})
    got = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": GOAL, "agent": "deep"}))
    Worker().tick(uuid.UUID(got[-1][1]["message"]["run_id"]))
    assert "User: I take notes on an iPad" in deep["conversation"]


def test_revised_plan_needs_new_confirmation(people, model, deep, monkeypatch):
    alice, bob = people[:2]
    _, got = start(alice)
    run_id = got[-1][1]["message"]["run_id"]
    path = f"/api/v1/runs/{run_id}"
    worker = Worker()
    worker.tick(uuid.UUID(run_id))
    version = alice.get(path).json()["state_version"]
    change = {"expected_version": version, "instruction": "Focus on offline support"}
    assert bob.post(path + "/plan/changes", json=change).status_code == 404
    assert alice.post(path + "/plan/changes", json=change).status_code == 200
    assert alice.post(path + "/decision", json={"expected_version": version, "decision": "confirm"}).status_code == 409
    def revised(goal, tools, requirements, conversation=""):
        assert change["instruction"] in goal and "Find app A's price" in goal
        plan = two_searches_then_write(goal, tools, requirements)
        plan.summary = "Compare offline support"
        return plan
    monkeypatch.setattr(graph_module, "call_llm", revised)
    worker.tick(uuid.UUID(run_id))
    assert alice.get(path).json()["status"] == "PLAN_READY"
    assert alice.get(path + "/plan").json()["summary"] == "Compare offline support"
    latest = alice.get(path).json()["state_version"]
    assert alice.post(path + "/plan/changes", json={"expected_version": latest,
                      "instruction": "Do not email. Include a summary."}).status_code == 200
    def revised_again(goal, tools, requirements, conversation=""):
        assert change["instruction"] in goal and "Include a summary" in goal
        assert "notify.email" not in tools and not requirements.email_allowed
        return two_searches_then_write(goal, tools, requirements)
    monkeypatch.setattr(graph_module, "call_llm", revised_again)
    worker.tick(uuid.UUID(run_id))
    assert confirm(alice, run_id).status_code == 200
    worker.tick(uuid.UUID(run_id))
    assert alice.get(path).json()["status"] == "COMPLETED"
    assert "Focus on offline support" in deep["write"] and "Include a summary" in deep["write"]


@pytest.mark.parametrize("ending,content,status", [
    ("reject", "The run was rejected, so the rest of the plan didn't run.", "complete"),
    ("plan_fails", "I couldn't make a plan for this.", "failed"),
])
def test_a_run_that_doesnt_finish_says_why_in_the_chat(people, model, deep, monkeypatch, ending, content, status):
    alice = people[0]
    if ending == "plan_fails":
        monkeypatch.setattr(graph_module, "call_llm", lambda *a, **k: Plan(summary="No tool can do this", steps=[]))
    chat, got = start(alice)
    run_id = got[-1][1]["message"]["run_id"]
    Worker().tick(uuid.UUID(run_id))
    if ending == "reject":
        run = alice.get(f"/api/v1/runs/{run_id}").json()
        alice.post(f"/api/v1/runs/{run_id}/decision", json={"decision": "reject", "expected_version": run["state_version"]})
    message = alice.get(f"/api/v1/chats/{chat['id']}").json()["messages"][-1]
    assert message["content"].startswith(content) and message["status"] == status


def test_a_run_that_ended_before_its_message_was_saved_is_caught_up(people, model, deep, db):
    alice = people[0]
    chat, got = start(alice)
    message_id = uuid.UUID(got[-1][1]["message"]["id"])
    run = db.get(Run, uuid.UUID(got[-1][1]["message"]["run_id"]))
    run.status = "REJECTED"  # as if it finished while the message was still being written
    db.commit()
    shown = alice.get(f"/api/v1/chats/{chat['id']}").json()["messages"][-1]
    assert shown["status"] == "complete" and shown["content"].startswith("The run was rejected")
    db.expire_all()
    assert db.scalar(select(ChatMessage.status).where(ChatMessage.id == message_id)) == "complete"


def test_auto_never_starts_a_run_and_long_goals_are_refused(people, model, deep):
    alice = people[0]
    model["route"] = "chat"
    chat = alice.post("/api/v1/chats").json()
    alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": GOAL})
    assert "- `deep`:" not in "".join(model.get("asked", []))  # never offered to the router
    _, got = start(alice, "x" * 2001)
    assert got[-1][0] == "error" and got[-1][1]["error"].startswith("A Deep goal can be up to 2,000 characters")


def test_skills_are_offered_only_where_they_can_work(people, monkeypatch):
    from app.assistant import documents
    assert skills.unavailable({}) == set(skills.SKILLS)  # a research-page run: shopping team only
    chat = people[0].post("/api/v1/chats").json()
    assert skills.unavailable({"chat_id": chat["id"]}) == {"assistant.docs"}
    monkeypatch.setattr(documents, "listed", lambda chat_id: ["a document"])
    assert skills.unavailable({"chat_id": chat["id"]}) == set()


def test_a_shopping_decision_becomes_a_readable_answer():
    text = deep_agent.shopping_answer({
        "pick": {"name": "Sony WH-1000XM5", "price_inr": 24990, "store": "amazon", "url": "https://a.example/x",
                 "why": "Best noise cancelling"},
        "runners_up": [{"name": "Bose QC45", "price_inr": 22000, "store": "flipkart", "url": "", "why": "Cheaper"}],
        "caveats": ["Prices change daily"]})
    assert "**[Sony WH-1000XM5](https://a.example/x), ₹24,990 at amazon**" in text
    assert "- Bose QC45, ₹22,000 at flipkart: Cheaper" in text and "- Prices change daily" in text


def test_a_chat_run_emails_only_when_the_goal_asks(people, model, deep, monkeypatch):
    def shopping_with_email(goal, tools, requirements, conversation=""):
        deep["offered"].append(set(tools))
        team = ["agent.research", "agent.price", "agent.specs", "agent.review", "agent.critic", "agent.decision"]
        steps = [{"id": f"s{i}", "purpose": t, "tool": t, "args": {"query": "earbuds"} if i == 1 else {},
                  "depends_on": [] if i == 1 else [f"s{i - 1}"]} for i, t in enumerate(team, 1)]
        steps.append({"id": "s7", "purpose": "email", "tool": "notify.email", "args": {"subject": "Pick"},
                      "depends_on": ["s6"]})
        return Plan.model_validate({"summary": "Find earbuds", "steps": steps})
    monkeypatch.setattr(graph_module, "call_llm", shopping_with_email)
    alice = people[0]
    for goal, emails in (("Find the best earbuds under 5000 for running", False),
                         ("Find the best earbuds under 5000 and email me the pick", True)):
        _, got = start(alice, goal)
        run_id = got[-1][1]["message"]["run_id"]
        Worker().tick(uuid.UUID(run_id))
        tools = [s["tool"] for s in alice.get(f"/api/v1/runs/{run_id}/plan").json()["steps"]]
        assert ("notify.email" in deep["offered"][-1], "notify.email" in tools) == (emails, emails)
