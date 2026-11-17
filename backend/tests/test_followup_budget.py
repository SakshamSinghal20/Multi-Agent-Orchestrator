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
    monkeypatch.setattr(agents, "settings", replace(agents.settings, llm_model="groq:test", llm_fallbacks=()))
    monkeypatch.setattr(agents, "init_chat_model", lambda *a, **kw: seen.append(kw) or Model())
    agents.ask_llm(agents.FoundSpecs, "Extract", "Sources")
    with followup.model_budget(followup.Budget()):
        agents.ask_llm(agents.FoundSpecs, "Extract", "Sources")
    assert [(kw["max_retries"], kw["timeout"] <= 60) for kw in seen] == [(6, True), (0, True)]


def test_failed_model_hands_over_to_fallbacks_and_metrics_name_who_answered(monkeypatch):
    from dataclasses import replace
    from langchain_core.exceptions import OutputParserException
    failures: dict[str, Exception] = {"groq:big": RuntimeError("429 rate limited")}
    calls = []
    class Model:
        def __init__(self, name, kw):
            self.name = name
            calls.append((name, kw.get("max_retries")))
        def with_structured_output(self, *a, **kw):
            return self
        def invoke(self, messages):
            if self.name in failures:
                raise failures[self.name]
            return agents.FoundSpecs(specs=[])
    monkeypatch.setattr(agents, "settings", replace(agents.settings, llm_model="groq:big",
                                                    llm_fallbacks=("groq:small", "ollama:local")))
    monkeypatch.setattr(agents, "init_chat_model", lambda name, **kw: Model(name, kw))
    with research_session("fallback-test") as session:
        agents.ask_llm(agents.FoundSpecs, "Extract", "Sources")
        metrics = session.snapshot()["operations"]
    assert calls == [("groq:big", 0), ("groq:small", 0)]
    assert metrics["model.groq:big"]["errors"] == 1 and metrics["model.groq:small"]["errors"] == 0
    assert metrics["llm"]["calls"] == 1 and metrics["llm"]["errors"] == 0

    failures.update({"groq:small": RuntimeError("down"), "ollama:local": RuntimeError("refused")})
    with pytest.raises(RuntimeError, match="refused"):
        agents.ask_llm(agents.FoundSpecs, "Extract", "Sources")

    calls.clear()
    failures.clear()
    failures["groq:big"] = OutputParserException("bad shape", llm_output="{")
    with pytest.raises(OutputParserException):  # a malformed reply is repaired on the same model, never handed over
        agents.invoke_chain(agents.FoundSpecs, [])
    assert calls == [("groq:big", 0)]


def test_followup_model_timeout_shrinks_with_remaining_budget(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(followup.time, "monotonic", lambda: clock[0])
    with followup.model_budget(followup.Budget()):
        clock[0] = 50
        assert followup.model_timeout() == 10
        clock[0] = 60
        with pytest.raises(followup.BudgetExhausted):
            followup.model_timeout()
