import os
import tempfile
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite:///" + str(Path(tempfile.mkdtemp()) / "flow.db")
os.environ["EMBEDDED_WORKER"] = "false"
os.environ["DELIVERY_MODE"] = "demo"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Approval, Delivery  # noqa: E402
from app.service import run_worker_once  # noqa: E402


GOAL = "Research three competitor pricing pages, create a report, and email the summary."


def make_run(client):
    response = client.post("/runs", json={"goal": GOAL, "recipient": "review@example.com", "source_urls": []})
    assert response.status_code == 201, response.text
    assert response.json()["id"]
    return response.json()


def get_run(client, run_id):
    response = client.get(f"/api/v1/runs/{run_id}")
    assert response.status_code == 200
    return response.json()


def advance_to_approval(client):
    created = make_run(client)
    assert created["status"] == "CREATED"
    assert run_worker_once()
    planned = get_run(client, created["id"])
    assert planned["status"] == "PLAN_READY"
    assert [step["tool"] for step in planned["plan"]] == ["pricing.research", "report.create", "email.send"]
    assert client.post(f"/api/v1/runs/{created['id']}/confirm", json={"state_version": planned["state_version"]}).status_code == 200
    assert run_worker_once()
    assert run_worker_once()
    assert run_worker_once()
    awaiting = get_run(client, created["id"])
    assert awaiting["status"] == "AWAITING_APPROVAL"
    assert "DEMO DATA" in awaiting["report"]
    assert awaiting["delivery"] is None
    return awaiting


def test_complete_run_requires_exact_approval_and_sends_once():
    with TestClient(app) as client:
        awaiting = advance_to_approval(client)
        approval = awaiting["approval"]
        stale = client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            json={"decision": "APPROVE", "state_version": awaiting["state_version"] - 1},
        )
        assert stale.status_code == 409
        assert get_run(client, awaiting["id"])["delivery"] is None

        approved = client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            json={"decision": "APPROVE", "state_version": awaiting["state_version"]},
        )
        assert approved.status_code == 200
        assert run_worker_once()
        completed = get_run(client, awaiting["id"])
        assert completed["status"] == "COMPLETED"
        assert completed["delivery"]["mode"] == "demo"
        assert completed["delivery"]["receipt"].startswith("DEMO-OUTBOX")
        assert client.post(
            f"/api/v1/approvals/{approval['id']}/decision",
            json={"decision": "APPROVE", "state_version": completed["state_version"]},
        ).status_code == 409
        with SessionLocal() as db:
            count = db.scalar(select(func.count()).select_from(Delivery).where(Delivery.run_id == awaiting["id"]))
        assert count == 1
        assert [event["type"] for event in completed["events"]][-2:] == ["DELIVERY_COMPLETED", "RUN_COMPLETED"]


def test_rejection_never_dispatches_delivery():
    with TestClient(app) as client:
        awaiting = advance_to_approval(client)
        response = client.post(
            f"/api/v1/approvals/{awaiting['approval']['id']}/decision",
            json={"decision": "REJECT", "state_version": awaiting["state_version"], "reason": "Wrong recipient"},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "REJECTED"
        assert get_run(client, awaiting["id"])["delivery"] is None


def test_changed_payload_blocks_approval():
    with TestClient(app) as client:
        awaiting = advance_to_approval(client)
        with SessionLocal() as db:
            approval = db.get(Approval, awaiting["approval"]["id"])
            approval.payload = {**approval.payload, "recipient": "changed@example.com"}
            db.commit()
        response = client.post(
            f"/api/v1/approvals/{awaiting['approval']['id']}/decision",
            json={"decision": "APPROVE", "state_version": awaiting["state_version"]},
        )
        assert response.status_code == 409
        assert get_run(client, awaiting["id"])["delivery"] is None


def test_started_delivery_is_not_retried_after_restart():
    with TestClient(app) as client:
        awaiting = advance_to_approval(client)
        approval_id = awaiting["approval"]["id"]
        approved = client.post(
            f"/api/v1/approvals/{approval_id}/decision",
            json={"decision": "APPROVE", "state_version": awaiting["state_version"]},
        )
        assert approved.status_code == 200
        with SessionLocal() as db:
            approval = db.get(Approval, approval_id)
            approval.consumed = True
            db.add(Delivery(
                run_id=awaiting["id"], action_hash=approval.action_hash,
                mode="demo", status="SENDING", recipient=approval.payload["recipient"],
                subject=approval.payload["subject"], body=approval.payload["body"],
            ))
            db.commit()
        assert run_worker_once()
        current = get_run(client, awaiting["id"])
        assert current["status"] == "DELIVERY_UNCERTAIN"
        with SessionLocal() as db:
            count = db.scalar(select(func.count()).select_from(Delivery).where(Delivery.run_id == awaiting["id"]))
        assert count == 1
