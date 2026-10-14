import uuid

from app import agents
from app.tools import Call


def shoes_call():
    products = [{"name": "ASICS Jolt 4", "price_inr": 2249, "store": "amazon", "url": "https://a/1", "rating": None},
                {"name": "ASICS Tiger Runner II", "price_inr": 2149, "store": "flipkart", "url": "https://f/2", "rating": 4.2, "rating_count": 100}]
    return Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(), requirements={"budget_inr": 3000},
                input={"agent.research": {"candidates": products}, "agent.specs": {"products": [
                    {"name": products[0]["name"], "specs": [{"criterion": "Price", "value": "₹5999", "source_url": "https://a/1"}]}]}})


def test_critic_cannot_replace_current_offer_with_invented_price_or_rating(monkeypatch):
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundIssues(issues=[
        agents.FoundIssue(product=1, severity="high", issue="Price ₹5999 exceeds the ₹3000 budget"),
        agents.FoundIssue(product=2, severity="medium", issue="No rating listed"),
    ]))
    result = agents.critic(agents.CriticArgs(), shoes_call())
    assert not any("5999" in i.issue or "exceeds" in i.issue or "No rating listed" in i.issue for i in result.issues)


def test_reasoning_uses_offer_prices_and_store_ratings_instead_of_model_prose(monkeypatch):
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundDecision(
        pick=agents.FoundChoice(product=1, why="The only affordable option at ₹5999, highly rated"),
        runners_up=[agents.FoundChoice(product=2, why="₹5999 is over budget; no rating")],
        caveats=["Costs ₹5999"]))
    result = agents.decision(agents.DecisionArgs(), shoes_call())
    assert "₹2,249" in result.pick.why and "₹3,000" in result.pick.why
    assert "No verified store rating" in result.pick.why
    assert "₹2,149" in result.runners_up[0].why and "4.2/5" in result.runners_up[0].why
    assert "5999" not in str(result.model_dump()) and "only affordable" not in result.pick.why


def test_an_over_budget_model_pick_is_replaced_with_an_affordable_candidate(monkeypatch):
    call = shoes_call()
    call.input["agent.research"]["candidates"][0]["price_inr"] = 4000
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundDecision(
        pick=agents.FoundChoice(product=1, why="Fits budget"), runners_up=[], caveats=[]))
    result = agents.decision(agents.DecisionArgs(), call)
    assert result.pick.name == "ASICS Tiger Runner II" and result.pick.price_inr == 2149
