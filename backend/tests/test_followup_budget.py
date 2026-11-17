import pytest

from app import agents, followup
from app.runtime import research_session


def test_followup_clock_starts_when_research_begins(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(followup.time, "monotonic", lambda: clock[0])
    budget = followup.Budget()
    clock[0] = 1000
    budget.search()
    assert budget.started == 1000
    clock[0] += 60
    with pytest.raises(followup.BudgetExhausted, match="deadline"):
        budget.search()
    assert budget.searches == 1


def test_schema_repairs_spend_the_shared_model_budget(monkeypatch):
    from langchain_core.exceptions import OutputParserException
    invoked = []
    class Model:
        def with_structured_output(self, *a, **kw):
            return self
        def invoke(self, messages):
            invoked.append(messages)
            if len(invoked) == 1:
                raise OutputParserException("Invalid shape", llm_output="bad")
            return agents.FoundSpecs(specs=[])
    monkeypatch.setattr(agents, "init_chat_model", lambda *a, **kw: Model())
    budget = followup.Budget()
    with research_session("budget-test") as session:
        with followup.model_budget(budget):
            agents.ask_llm(agents.FoundSpecs, "Extract", "Sources")
        with pytest.raises(followup.BudgetExhausted, match="model-call"):
            with followup.model_budget(budget):
                agents.ask_llm(agents.FoundSpecs, "Extract", "Sources")
        metrics = session.snapshot()["operations"]
    assert budget.model_calls == 2 and len(invoked) == 2
    assert metrics["llm"]["calls"] == 2 and metrics["llm"]["errors"] == 1


def test_followup_budget_is_shared_only_within_one_invocation():
    with followup.followup_scope():
        first = followup.current_budget()
        first.search()
        assert followup.current_budget().searches == 1
    with followup.followup_scope():
        assert followup.current_budget().searches == 0


def test_hosted_followup_calls_do_not_retry_past_the_deadline(monkeypatch):
    from dataclasses import replace
    seen = []
    class Model:
        def with_structured_output(self, *a, **kw):
            return self
        def invoke(self, messages):
            return agents.FoundSpecs(specs=[])
    monkeypatch.setattr(agents, "settings", replace(agents.settings, llm_model="groq:test"))
    monkeypatch.setattr(agents, "init_chat_model", lambda *a, **kw: seen.append(kw) or Model())
    agents.ask_llm(agents.FoundSpecs, "Extract", "Sources")
    with followup.model_budget(followup.Budget()):
        agents.ask_llm(agents.FoundSpecs, "Extract", "Sources")
    assert [(kw["max_retries"], kw["timeout"] <= 60) for kw in seen] == [(6, True), (0, True)]


def test_followup_model_timeout_shrinks_with_remaining_budget(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(followup.time, "monotonic", lambda: clock[0])
    with followup.model_budget(followup.Budget()):
        clock[0] = 50
        assert followup.model_timeout() == 10
        clock[0] = 60
        with pytest.raises(followup.BudgetExhausted):
            followup.model_timeout()
