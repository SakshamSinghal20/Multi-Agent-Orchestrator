from datetime import datetime, timezone
import uuid

from fastapi.testclient import TestClient

from app import graph
from app.evidence import capture_evidence
from app.main import app
from app.schemas import Criterion, Plan, PlanStep, Requirements
from app.worker import Worker


def test_evidence_timestamps_survive_plan_and_audit_jsonb(monkeypatch):
    at = datetime(2026, 11, 12, tzinfo=timezone.utc)
    evidence = capture_evidence("requirements", "Compare battery endurance", "https://guide.example/",
                                "Compare battery endurance", "Compare battery endurance", at)
    req = Requirements(category="headphones", budget_inr=None, uses=[], must_haves=[], criteria=[
        Criterion(name="Battery", target="Compare battery endurance", why="Compare", source_url=evidence.source_url,
                  evidence_quote=evidence.evidence_quote, evidence=evidence)])
    monkeypatch.setattr(graph, "extract_requirements", lambda goal: req)
    monkeypatch.setattr(graph, "call_llm", lambda *args: Plan(summary="Compare headphones", steps=[
        PlanStep(id="s1", purpose="Research", tool="agent.research", args={"query": "headphones"})]))
    client = TestClient(app)
    run_id = client.post("/api/v1/runs", json={"goal": "Find headphones. Do not email."}).json()["id"]
    Worker().tick(uuid.UUID(run_id))
    plan = client.get(f"/api/v1/runs/{run_id}/plan").json()
    assert plan["requirements"]["criteria"][0]["evidence"]["retrieved_at"] == "2026-11-12T00:00:00Z"
    events = client.get(f"/api/v1/runs/{run_id}/events").json()
    assert any(e["event_type"] == "PLAN_SAVED" for e in events)
