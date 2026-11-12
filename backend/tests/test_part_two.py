import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import agents, tools, web
from app.tools import Call
from app.runtime import research_session


def test_followup_reads_targeted_page_and_resolves_missing_required_spec(monkeypatch):
    url = "https://maker.example/device/specs"
    call = Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(),
                input={"agent.research": {"candidates": [{"name": "Device X1", "url": "https://shop.example/x1",
                       "store": "amazon", "price_inr": 1000}]}},
                requirements={"criteria": [{"name": "RAM", "target": "at least 16 GB", "advisory": False}]})
    queries = []
    monkeypatch.setattr(agents, "read_page", lambda address, *a, **kw: "Device X1 RAM: 16 GB." if address == url else "No specs.")
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {})
    monkeypatch.setattr(web, "search", lambda query, n=5: queries.append(query) or [
        {"url": url, "title": "Device X1 official specifications RAM", "snippet": "Device X1 RAM"}])
    def model(schema, system, human):
        return agents.FoundSpecs(specs=[agents.Spec(criterion="RAM", value="16 GB", source_url=url)]) if url in human else agents.FoundSpecs(specs=[])
    monkeypatch.setattr(agents, "ask_llm", model)
    with research_session(str(call.run_id)):
        result = agents.specs(agents.SpecsArgs(), call)
    assert result.products[0].specs[0].value == "16 GB"
    assert result.followups[0].status == "resolved"
    assert result.followups[0].searches == 1 and "RAM" in queries[0]
    assert result.products[0].specs[0].evidence[0].source_kind == "page"


def test_followup_limits_searches_and_keeps_unknowns(monkeypatch):
    call = Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(),
                input={"agent.research": {"candidates": [{"name": "Device X1", "url": "https://shop.example/x1"}]}},
                requirements={"criteria": [{"name": n, "target": "required", "advisory": False}
                                           for n in ["RAM", "Weight", "Battery"]]})
    searches = []
    monkeypatch.setattr(agents, "read_page", lambda *a, **kw: "No information.")
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {})
    monkeypatch.setattr(web, "search", lambda q, n=5: searches.append(q) or [])
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundSpecs(specs=[]))
    with research_session(str(call.run_id)):
        result = agents.specs(agents.SpecsArgs(), call)
    assert len(searches) == 2
    assert all(s.value == "unknown" for s in result.products[0].specs)
    assert any(f.status == "budget_exhausted" for f in result.followups)


def test_cached_source_timestamp_is_used_for_saved_evidence(monkeypatch):
    from app.runtime import SourceText
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    url = "https://shop.example/x1"
    call = Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(),
                input={"agent.research": {"candidates": [{"name": "Device X1", "url": url}]}},
                requirements={"criteria": [{"name": "RAM", "target": "16 GB"}]})
    monkeypatch.setattr(agents, "read_page", lambda *a, **kw: SourceText("RAM: 16 GB.", retrieved_at=at))
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {})
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundSpecs(specs=[agents.Spec(criterion="RAM", value="16 GB", source_url=url)]))
    evidence = agents.specs(agents.SpecsArgs(), call).products[0].specs[0].evidence[0]
    assert evidence.retrieved_at == at


def test_metrics_endpoint_reports_legacy_absence_and_unknown_run():
    from app.main import app
    client = TestClient(app)
    run_id = client.post("/api/v1/runs", json={"goal": "Find headphones. Do not email."}).json()["id"]
    response = client.get(f"/api/v1/runs/{run_id}/metrics")
    assert response.status_code == 200
    assert response.json()["available"] is False
    assert client.get(f"/api/v1/runs/{uuid.uuid4()}/metrics").status_code == 404


def test_followup_retains_disagreement_instead_of_silently_replacing_sources(monkeypatch):
    shop, other, maker = "https://shop.example/x1", "https://review.example/x1", "https://maker.example/x1"
    call = Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(),
                input={"agent.research": {"candidates": [{"name": "Device X1", "url": shop}]}},
                requirements={"criteria": [{"name": "RAM", "target": "16 GB", "advisory": False}]})
    monkeypatch.setattr(agents, "read_page", lambda *a, **kw: "Device X1 RAM: 16 GB.")
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {other: "Device X1 RAM: 8 GB."})
    monkeypatch.setattr(web, "search", lambda *a, **kw: [{"url": maker, "title": "Device X1 official specs", "snippet": ""}])
    def model(schema, system, human):
        return agents.FoundSpecs(specs=[agents.Spec(criterion="RAM", value="16 GB", source_url=maker)]) if maker in human else agents.FoundSpecs(specs=[
            agents.Spec(criterion="RAM", value="16 GB", source_url=shop), agents.Spec(criterion="RAM", value="8 GB", source_url=other)])
    monkeypatch.setattr(agents, "ask_llm", model)
    with research_session(str(call.run_id)):
        result = agents.specs(agents.SpecsArgs(), call)
    spec = result.products[0].specs[0]
    assert spec.value == "unknown" and spec.status == "conflicting"
    assert {e.source_url for e in spec.evidence} == {shop, other, maker}
    assert result.followups[0].status == "conflicting"


def test_followup_deadline_prevents_starting_another_fetch(monkeypatch):
    from app import followup
    clock = [0.0]
    monkeypatch.setattr(followup.time, "monotonic", lambda: clock[0])
    shop, maker = "https://shop.example/x1", "https://maker.example/x1"
    call = Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(),
                input={"agent.research": {"candidates": [{"name": "Device X1", "url": shop}]}},
                requirements={"criteria": [{"name": "RAM", "target": "16 GB", "advisory": False}]})
    reads = []
    monkeypatch.setattr(agents, "read_page", lambda url, *a, **kw: reads.append(url) or "No specs.")
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {})
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundSpecs(specs=[]))
    def search(*a, **kw):
        clock[0] = 61
        return [{"url": maker, "title": "Device X1 specs", "snippet": ""}]
    monkeypatch.setattr(web, "search", search)
    with research_session(str(call.run_id)), followup.followup_scope():
        result = agents.specs(agents.SpecsArgs(), call)
    assert maker not in reads
    assert result.followups[0].status == "budget_exhausted"
