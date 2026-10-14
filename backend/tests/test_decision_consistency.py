import uuid
import pytest

from app import agents
from app.tools import Call


def shopping_call():
    products = [{"name": "Butterfly Plus 750W", "price_inr": 2849, "store": "flipkart", "url": "https://f/plus"},
                {"name": "Butterfly Rapid 750W", "price_inr": 2649, "store": "flipkart", "url": "https://f/rapid"}]
    return Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(),
                requirements={"criteria": [{"name": "Motor power", "target": "at least 900W", "advisory": False},
                                           {"name": "Comfort", "target": "Comfortable"}]},
                input={"agent.research": {"candidates": products}, "agent.specs": {"products": [
                    {"name": p["name"], "specs": [{"criterion": "Motor power", "value": "750W", "source_url": p["url"]},
                                                  {"criterion": "Comfort", "value": "unknown", "source_url": ""}]} for p in products]}})


def test_equal_specs_receive_equal_numeric_verdicts_and_unknowns_stay_unknown(monkeypatch):
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundIssues(issues=[
        agents.FoundIssue(product=1, severity="low", issue="750W exceeds the 900W minimum"),
        agents.FoundIssue(product=2, severity="high", issue="Motor power: 750W below 900W")]))
    result = agents.critic(agents.CriticArgs(), shopping_call())
    for product in ["Butterfly Plus 750W", "Butterfly Rapid 750W"]:
        issues = [i for i in result.issues if i.product == product]
        assert any(i.severity == "high" and "below" in i.issue for i in issues)
        assert any("Comfort" in i.issue and "unknown" in i.issue for i in issues)
    assert not any("exceeds" in i.issue for i in result.issues)


def test_decision_cannot_turn_unknown_or_failed_specs_into_confirmed_claims(monkeypatch):
    call = shopping_call()
    call.input["agent.critic"] = {"issues": [{"product": "Butterfly Plus 750W", "severity": "high",
                                              "issue": "Motor power: 750W, below the required 900W"}]}
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundDecision(
        pick=agents.FoundChoice(product=1, why="750W exceeds 900W. All criteria and Comfort are confirmed."),
        runners_up=[agents.FoundChoice(product=2, why="750W falls below 900W")], caveats=[]))
    with pytest.raises(ValueError, match="No candidate meets"):
        agents.decision(agents.DecisionArgs(), call)
    call.requirements["criteria"][0]["target"] = "750W"
    call.input["agent.critic"] = {"issues": [{"product": "Butterfly Plus 750W", "severity": "medium",
                                              "issue": "Comfort: unknown; verify before buying"}]}
    result = agents.decision(agents.DecisionArgs(), call)
    assert "exceeds" not in result.pick.why and "confirmed" not in result.pick.why
    assert any("unknown" in c for c in result.caveats)
    assert result.pick.name == "Butterfly Plus 750W"
