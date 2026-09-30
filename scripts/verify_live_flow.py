"""Exercise the running API, worker, Ollama, and inbox against local Postgres."""

import json
import sys
import time
import uuid
from pathlib import Path

import httpx
from sqlalchemy import func, select, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import (  # noqa: E402
    Approval, AuditEvent, Decision, InboxDelivery, Outbox, Plan, Run,
    SessionLocal, Step, ToolRegistry, engine,
)


API = "http://127.0.0.1:8000"
INBOX = "http://127.0.0.1:8001"
GOAL = "First echo 'Live verification message'. Then send 'Live verification message' to the local inbox."


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def show(label: str, data: object) -> None:
    print(f"{label}: {json.dumps(data, default=str, sort_keys=True)}", flush=True)


def wait_for(client: httpx.Client, run_id: str, target: str, timeout: float = 360) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/runs/{run_id}")
        response.raise_for_status()
        run = response.json()
        if run["status"] != last:
            show("status", {"status": run["status"], "version": run["state_version"]})
            last = run["status"]
        if run["status"] == target:
            return run
        check(run["status"] not in {"PLANNING_FAILED", "EXECUTION_FAILED", "REJECTED", "ABORTED"},
              f"Run failed before {target}: {run['error']}")
        time.sleep(0.5)
    raise TimeoutError(f"Run did not reach {target}; last status was {last}")


def main() -> None:
    with engine.connect() as connection:
        identity = connection.execute(text(
            "SELECT current_database(), inet_server_port(), current_setting('server_version'), "
            "(SELECT version_num FROM alembic_version)"
        )).one()
    show("postgres", {"database": identity[0], "port": identity[1],
                      "version": identity[2], "migration": identity[3]})
    check(identity[0] == "orchestrator" and identity[1] == 5433 and identity[3] == "0003",
          "Database is not the expected TablePlus-connected orchestrator database")

    with SessionLocal() as db:
        before = db.scalar(select(func.count()).select_from(Run))
        registry = db.execute(select(ToolRegistry.name).where(ToolRegistry.active.is_(True))).scalars().all()
    show("baseline", {"runs": before, "active_tools": registry})
    check({"text.echo", "inbox.send"}.issubset(registry), "Required tools are not registered")

    with httpx.Client(base_url=API, timeout=20) as client:
        response = client.post("/api/v1/runs", json={"goal": GOAL})
        check(response.status_code == 201, f"Create returned {response.status_code}: {response.text}")
        created = response.json()
        run_id = created["id"]
        run_uuid = uuid.UUID(run_id)
        show("created", {"id": run_id, "request_id": response.headers.get("X-Request-ID")})

        with SessionLocal() as db:
            run = db.get(Run, run_uuid)
            creation = db.execute(select(AuditEvent).where(
                AuditEvent.run_id == run_uuid, AuditEvent.event_type == "RUN_CREATED"
            )).scalar_one()
            check(run.goal == GOAL and creation.payload["goal"] == GOAL,
                  "Creation goal was not persisted before the 201 response")
        show("creation_persisted", {"run": str(run.id), "event_sequence": creation.sequence})

        planned = wait_for(client, run_id, "PLAN_READY")
        plan_response = client.get(f"/api/v1/runs/{run_id}/plan")
        plan_response.raise_for_status()
        plan_api = plan_response.json()
        with SessionLocal() as db:
            plan = db.execute(select(Plan).where(Plan.run_id == run_uuid)).scalar_one()
            steps = db.execute(select(Step).where(Step.run_id == run_uuid)
                               .order_by(Step.position)).scalars().all()
            events = db.execute(select(AuditEvent.event_type).where(
                AuditEvent.run_id == run_uuid).order_by(AuditEvent.sequence)).scalars().all()
            check(plan.model == "qwen3.5:4b" and plan.id == uuid.UUID(plan_api["id"]),
                  "Real Ollama plan was not stored or exposed by the API")
            check([step.tool for step in steps] == ["text.echo", "inbox.send"],
                  f"Unexpected planned tools: {[step.tool for step in steps]}")
            check(all(step.status == "PENDING" for step in steps), "Plan steps should start pending")
            check(events == ["RUN_CREATED", "PLANNING_STARTED", "PLAN_SAVED"],
                  f"Unexpected planning audit history: {events}")
        show("plan_persisted", {"plan_id": str(plan.id), "model": plan.model,
                                "steps": [{"id": str(step.id), "position": step.position,
                                           "tool": step.tool, "status": step.status}
                                          for step in steps], "events": events})

        response = client.post(f"/api/v1/runs/{run_id}/decision", json={
            "decision": "confirm", "expected_version": planned["state_version"]})
        response.raise_for_status()
        waiting = wait_for(client, run_id, "AWAITING_APPROVAL")
        with SessionLocal() as db:
            steps = db.execute(select(Step).where(Step.run_id == run_uuid)
                               .order_by(Step.position)).scalars().all()
            approval = db.execute(select(Approval).where(Approval.run_id == run_uuid)).scalar_one()
            outbox = db.execute(select(Outbox).where(Outbox.run_id == run_uuid)).scalar_one()
            decisions = db.execute(select(Decision).where(Decision.run_id == run_uuid)).scalars().all()
            delivery_count = db.scalar(select(func.count()).select_from(InboxDelivery).where(
                InboxDelivery.run_id == run_uuid))
            check([(step.tool, step.status) for step in steps] ==
                  [("text.echo", "COMPLETED"), ("inbox.send", "PENDING")],
                  "Safe step or pending send step was not persisted")
            check(steps[0].result == {"text": steps[0].arguments["text"]},
                  "Safe step result was not persisted")
            check(approval.status == "PENDING" and outbox.status == "PENDING"
                  and approval.payload == outbox.payload and delivery_count == 0,
                  "Approval gate sent content early or did not save exact payload")
            check([(decision.kind, decision.value) for decision in decisions] ==
                  [("plan", "confirm")], "Plan decision was not persisted")
            approval_id = str(approval.id)
        show("approval_gate_persisted", {"safe_step_result": steps[0].result,
                                         "approval_id": approval_id, "outbox_key": str(outbox.delivery_key),
                                         "payload": approval.payload, "deliveries_before_approval": delivery_count})

        response = client.post(f"/api/v1/runs/{run_id}/approvals/{approval_id}/decision", json={
            "decision": "approve", "expected_version": waiting["state_version"]})
        response.raise_for_status()
        completed = wait_for(client, run_id, "COMPLETED")

        with SessionLocal() as db:
            run = db.get(Run, run_uuid)
            steps = db.execute(select(Step).where(Step.run_id == run_uuid)
                               .order_by(Step.position)).scalars().all()
            decisions = db.execute(select(Decision).where(Decision.run_id == run_uuid)
                                   .order_by(Decision.created_at)).scalars().all()
            approval = db.execute(select(Approval).where(Approval.run_id == run_uuid)).scalar_one()
            outbox = db.execute(select(Outbox).where(Outbox.run_id == run_uuid)).scalar_one()
            deliveries = db.execute(select(InboxDelivery).where(
                InboxDelivery.run_id == run_uuid)).scalars().all()
            events = db.execute(select(AuditEvent).where(AuditEvent.run_id == run_uuid)
                                .order_by(AuditEvent.sequence)).scalars().all()
            after = db.scalar(select(func.count()).select_from(Run))
            check(after == before + 1, "Exactly one accepted goal should add exactly one run")
            check(run.status == completed["status"] == "COMPLETED", "Final run status was not persisted")
            check(all(step.status == "COMPLETED" and step.result for step in steps),
                  "Step result or status was not persisted")
            check([(decision.kind, decision.value) for decision in decisions] ==
                  [("plan", "confirm"), ("approval", "approve")],
                  "Both decisions were not persisted")
            check(approval.status == "APPROVED" and outbox.status == "DELIVERED"
                  and outbox.attempts >= 1, "Approval or delivery record was not persisted")
            check(len(deliveries) == 1 and deliveries[0].delivery_key == outbox.delivery_key
                  and deliveries[0].message == outbox.payload["message"],
                  "Exactly one matching inbox delivery was not persisted")
            expected = ["RUN_CREATED", "PLANNING_STARTED", "PLAN_SAVED", "PLAN_CONFIRMED",
                        "STEP_COMPLETED", "APPROVAL_REQUESTED", "SEND_APPROVED",
                        "STEP_COMPLETED", "RUN_COMPLETED"]
            check([event.event_type for event in events] == expected,
                  f"Audit history incomplete: {[event.event_type for event in events]}")
            check([event.sequence for event in events] ==
                  sorted(event.sequence for event in events), "Audit events are out of order")
            delivery_key = str(outbox.delivery_key)
            delivered_id = str(deliveries[0].id)
            delivered_message = deliveries[0].message
        show("final_persisted", {"run_id": run_id, "status": run.status, "state_version": run.state_version,
                                 "steps": [{"position": step.position, "tool": step.tool,
                                            "status": step.status, "result": step.result}
                                           for step in steps],
                                 "decisions": [{"kind": decision.kind, "value": decision.value}
                                               for decision in decisions],
                                 "approval": approval.status, "outbox": outbox.status,
                                 "delivery_id": delivered_id,
                                 "events": [{"sequence": event.sequence, "type": event.event_type}
                                            for event in events]})

        duplicate = httpx.post(f"{INBOX}/deliveries", json={
            "delivery_key": delivery_key, "run_id": run_id, "message": delivered_message}, timeout=10)
        duplicate.raise_for_status()
        check(duplicate.json()["id"] == delivered_id, "Inbox did not deduplicate the delivery key")
        with SessionLocal() as db:
            count = db.scalar(select(func.count()).select_from(InboxDelivery).where(
                InboxDelivery.run_id == run_uuid))
        check(count == 1, "Duplicate delivery created an extra inbox row")
        show("dedup_verified", {"delivery_key": delivery_key, "delivery_rows": count})


if __name__ == "__main__":
    main()
