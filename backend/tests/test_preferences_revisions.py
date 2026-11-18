import uuid

from fastapi.testclient import TestClient
from app.main import app
from app.db import Plan, Run

client = TestClient(app)


def test_preferences_are_versioned_editable_and_deletable():
    original = client.get("/api/v1/preferences")
    assert original.status_code == 200
    version = original.json()["version"]
    saved = client.put("/api/v1/preferences", json={"expected_version": version, "data": {
        "budget_inr": 60000, "excluded_brands": ["Example"], "priorities": ["battery life"]}})
    assert saved.status_code == 200
    assert saved.json()["version"] == version + 1
    assert client.put("/api/v1/preferences", json={"expected_version": version, "data": {}}).status_code == 409
    cleared = client.delete(f"/api/v1/preferences?expected_version={version+1}")
    assert cleared.status_code == 200 and cleared.json()["data"]["budget_inr"] is None
    assert cleared.json()["version"] == version + 2


def test_current_request_overrides_saved_preferences():
    from app.preferences import effective_requirements
    from app.schemas import Requirements
    req = Requirements(category="headphones", budget_inr=None, uses=[], must_haves=[])
    context = {"preferences": {"version": 1, "data": {"budget_inr": 5000, "excluded_brands": ["Sony"], "priorities": ["battery"]}}}
    updated = effective_requirements("Find Sony WH-1000XM5 headphones under INR 35000", req, context)
    assert updated.budget_inr == 35000 and "Sony" not in updated.excluded_brands
    no_budget = effective_requirements("Find headphones without a budget limit", req, context)
    assert no_budget.budget_inr is None
    inherited = effective_requirements("Find headphones for commuting", req, context)
    assert inherited.budget_inr == 5000 and "Sony" in inherited.excluded_brands
    direct = effective_requirements("Sony headphones under INR 10000", req, context)
    assert "Sony" not in direct.excluded_brands


def completed_parent(db):
    response = client.post("/api/v1/runs", json={"goal": "Find a laptop under INR 60000. Do not email.", "use_preferences": False})
    run = db.get(Run, uuid.UUID(response.json()["id"]))
    run.status, run.plan_version = "COMPLETED", 1
    plan = Plan(run_id=run.id, version=1, summary="Original", model="fixture", requirements={
        "category": "laptop", "budget_inr": 60000, "uses": ["programming"], "must_haves": [], "criteria": []})
    db.add(plan)
    db.commit()
    return run, plan


def test_revision_confirmation_is_idempotent_and_preserves_original(db):
    run, plan = completed_parent(db)
    proposed = client.post(f"/api/v1/runs/{run.id}/revisions", json={"expected_version": run.state_version,
        "patch": {"budget_inr": 80000, "priorities": ["battery life"]}, "reason": "Increase budget"})
    assert proposed.status_code == 201, proposed.text
    revision = proposed.json()
    assert revision["requirements"]["budget_inr"] == 80000 and revision["version"] == 1
    url = f"/api/v1/runs/{run.id}/revisions/{revision['id']}/decision"
    decision = {"decision": "confirm", "expected_version": run.state_version}
    confirmed = client.post(url, json=decision)
    assert confirmed.status_code == 200, confirmed.text
    child = confirmed.json()["child_run_id"]
    assert child and child != str(run.id)
    assert client.post(url, json=decision).json()["child_run_id"] == child
    child_data = client.get(f"/api/v1/runs/{child}").json()
    assert child_data["context"]["parent_run_id"] == str(run.id)
    assert child_data["status"] == "CREATED" and "Do not email" in child_data["goal"]
    db.refresh(run); db.refresh(plan)
    assert run.status == "COMPLETED" and plan.requirements["budget_inr"] == 60000


def test_rejected_revision_does_not_start_research_and_stale_versions_fail(db):
    run, plan = completed_parent(db)
    assert client.post(f"/api/v1/runs/{run.id}/revisions", json={"expected_version": run.state_version + 1,
        "patch": {"budget_inr": 80000}}).status_code == 409
    proposal = client.post(f"/api/v1/runs/{run.id}/revisions", json={"expected_version": run.state_version,
        "patch": {}, "refresh_prices": True}).json()
    rejected = client.post(f"/api/v1/runs/{run.id}/revisions/{proposal['id']}/decision",
                           json={"expected_version": run.state_version, "decision": "reject"})
    assert rejected.status_code == 200 and rejected.json()["child_run_id"] is None
    assert rejected.json()["status"] == "REJECTED"


def test_confirmed_revision_planner_uses_authoritative_snapshot(db, monkeypatch):
    from app import graph
    from app.schemas import Plan as PlanSchema
    from app.worker import Worker
    from sqlalchemy import select

    run, _ = completed_parent(db)
    proposal = client.post(f"/api/v1/runs/{run.id}/revisions", json={
        "expected_version": run.state_version, "patch": {"budget_inr": 80000,
        "priorities": ["battery life"], "requested_models": ["Example Model 32"]}}).json()
    child_id = uuid.UUID(client.post(f"/api/v1/runs/{run.id}/revisions/{proposal['id']}/decision",
        json={"expected_version": run.state_version, "decision": "confirm"}).json()["child_run_id"])
    observed = []
    def fake_plan(goal, tools, requirements, conversation=""):
        observed.append(requirements)
        assert "notify.email" not in tools
        return PlanSchema.model_validate({"summary": "Updated research", "steps": [{"id": "research",
            "purpose": "Find current candidates", "tool": "agent.research", "args": {"query": "laptop"}, "depends_on": []}]})
    monkeypatch.setattr(graph, "call_llm", fake_plan)
    worker = Worker("revision-fixture")
    assert worker.claim(child_id) == child_id
    try:
        assert graph.planner({"run_id": str(child_id)}, {"configurable": {"worker_id": worker.worker_id}})["status"] == "PLAN_READY"
    finally:
        worker.release(child_id)
    saved = db.scalar(select(Plan).where(Plan.run_id == child_id))
    assert observed[0].budget_inr == 80000 and observed[0].priorities == ["battery life"]
    assert saved.requirements["requested_models"] == ["Example Model 32"]
    assert saved.requirements["email_allowed"] is False
    db.refresh(run)
    assert run.status == "COMPLETED"


def test_replacing_models_removes_the_old_derived_must_have(db):
    run, plan = completed_parent(db)
    plan.requirements = {**plan.requirements, "requested_models": ["Old Model 1"],
                         "must_haves": ["Old Model 1", "backlit keyboard"]}
    db.commit()
    response = client.post(f"/api/v1/runs/{run.id}/revisions", json={
        "expected_version": run.state_version, "patch": {"requested_models": ["New Model 2"]}})
    assert response.status_code == 201
    requirements = response.json()["requirements"]
    assert requirements["requested_models"] == ["New Model 2"]
    assert requirements["must_haves"] == ["backlit keyboard"]
