"""Run state transitions and the database-backed worker."""

import hashlib
import json
import threading
import time
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.models import Approval, AuditEvent, Delivery, Run, Step, utcnow
from app.providers import TOOL_REGISTRY, build_report, collect_sources, create_plan, send_email, validate_delivery


def add_event(db: Session, run_id: str, event_type: str, actor: str, payload: dict | None = None) -> None:
    db.add(AuditEvent(run_id=run_id, event_type=event_type, actor=actor, payload=payload or {}))


def action_hash(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def create_run(db: Session, goal: str, recipient: str, urls: list[str]) -> Run:
    run = Run(goal=goal.strip(), recipient=recipient.strip().lower(), source_urls=urls)
    db.add(run)
    db.flush()
    add_event(db, run.id, "RUN_CREATED", "operator", {"goal": run.goal, "recipient": run.recipient})
    db.commit()
    return run


def confirm_plan(db: Session, run_id: str, version: int) -> Run:
    run = db.execute(select(Run).where(Run.id == run_id).with_for_update()).scalar_one_or_none()
    if run is None:
        raise LookupError("Run not found")
    if run.status != "PLAN_READY" or run.state_version != version:
        raise ValueError("The plan changed or is no longer ready. Refresh the run before confirming.")
    run.status = "EXECUTING"
    run.state_version += 1
    add_event(db, run.id, "PLAN_CONFIRMED", "operator", {"plan_version": 1})
    db.commit()
    return run


def decide_approval(db: Session, approval_id: str, decision: str, version: int, reason: str = "") -> Run:
    approval = db.execute(select(Approval).where(Approval.id == approval_id).with_for_update()).scalar_one_or_none()
    if approval is None:
        raise LookupError("Approval not found")
    run = db.execute(select(Run).where(Run.id == approval.run_id).with_for_update()).scalar_one_or_none()
    if run is None:
        raise LookupError("Run not found")
    if run.status != "AWAITING_APPROVAL" or run.state_version != version or approval.status != "PENDING":
        raise ValueError("This approval is stale. Refresh the run and review the current action.")
    if approval.expires_at.replace(tzinfo=None) <= utcnow().replace(tzinfo=None):
        raise ValueError("This approval expired. Create a new run to review a fresh action.")
    if action_hash(approval.payload) != approval.action_hash:
        raise ValueError("The action changed after review. Approval was blocked.")
    if decision not in ("APPROVE", "REJECT"):
        raise ValueError("Decision must be APPROVE or REJECT")
    approval.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
    approval.decided_at = utcnow()
    approval.reason = reason.strip() or None
    run.status = "EXECUTING" if decision == "APPROVE" else "REJECTED"
    run.state_version += 1
    add_event(db, run.id, "ACTION_APPROVED" if decision == "APPROVE" else "ACTION_REJECTED", "reviewer", {"approval_id": approval.id, "reason": approval.reason})
    db.commit()
    return run


def _release(db: Session, run: Run) -> None:
    run.lease_owner = None
    run.lease_until = None
    db.commit()


def _fail(db: Session, run: Run, message: str, event_type: str = "RUN_FAILED") -> None:
    run.status = "EXECUTION_FAILED" if run.plan else "PLANNING_FAILED"
    run.error = message[:1000]
    run.state_version += 1
    add_event(db, run.id, event_type, "worker", {"reason": run.error})
    _release(db, run)


def _claim_run(db: Session, owner: str) -> Run | None:
    now = utcnow()
    candidate = db.execute(
        select(Run)
        .where(Run.status.in_(("CREATED", "PLANNING", "EXECUTING")))
        .where(or_(Run.lease_until.is_(None), Run.lease_until < now))
        .order_by(Run.created_at)
        .with_for_update(skip_locked=True)
        .limit(1)
    ).scalar_one_or_none()
    if candidate is None:
        return None
    candidate.lease_owner = owner
    candidate.lease_until = now + timedelta(minutes=5)
    db.commit()
    return candidate


def _plan(db: Session, run: Run) -> None:
    if run.status == "CREATED":
        run.status = "PLANNING"
        run.state_version += 1
        add_event(db, run.id, "PLANNING_STARTED", "worker", {"registry": list(TOOL_REGISTRY)})
        db.commit()
    try:
        plan = create_plan(run.goal, run.source_urls, run.recipient)
        run.plan = plan
        for ordinal, item in enumerate(plan, 1):
            db.add(Step(run_id=run.id, ordinal=ordinal, name=item["name"], tool=item["tool"], args=item["args"]))
        run.status = "PLAN_READY"
        run.state_version += 1
        add_event(db, run.id, "PLAN_READY", "planner", {"steps": len(plan)})
        _release(db, run)
    except Exception as exc:
        db.rollback()
        run = db.get(Run, run.id)
        _fail(db, run, str(exc))


def _email_payload(run: Run, step: Step) -> dict:
    report = run.report or ""
    return {
        "run_id": run.id,
        "step_id": step.id,
        "tool": "email.send",
        "recipient": run.recipient,
        "subject": "Your pricing research report",
        "body": report,
        "report_sha256": hashlib.sha256(report.encode("utf-8")).hexdigest(),
    }


def _execute(db: Session, run: Run) -> None:
    steps = db.execute(select(Step).where(Step.run_id == run.id).order_by(Step.ordinal)).scalars().all()
    if not steps:
        _fail(db, run, "The confirmed plan has no executable steps")
        return
    step = next((item for item in steps if item.status != "COMPLETED"), None)
    if step is None:
        run.status = "COMPLETED"
        run.state_version += 1
        add_event(db, run.id, "RUN_COMPLETED", "worker")
        _release(db, run)
        return
    if step.tool == "email.send":
        _execute_email(db, run, step)
        return
    if step.tool not in TOOL_REGISTRY or TOOL_REGISTRY[step.tool]["irreversible"]:
        _fail(db, run, f"Unregistered or unexpected tool: {step.tool}")
        return
    step.status = "RUNNING"
    step.started_at = utcnow()
    add_event(db, run.id, "STEP_STARTED", "worker", {"step_id": step.id, "tool": step.tool})
    db.commit()
    try:
        if step.tool == "pricing.research":
            result = {"sources": collect_sources(step.args["source_urls"])}
        elif step.tool == "report.create":
            previous = steps[0].result or {}
            if len(previous.get("sources", [])) != 3:
                raise ValueError("Three source records are required before creating the report")
            report = build_report(run.goal, previous["sources"])
            result = {"report": report, "sha256": hashlib.sha256(report.encode("utf-8")).hexdigest()}
            run.report = report
        else:
            raise ValueError(f"No adapter for {step.tool}")
        step.result = result
        step.status = "COMPLETED"
        step.finished_at = utcnow()
        run.state_version += 1
        add_event(db, run.id, "STEP_COMPLETED", "worker", {"step_id": step.id, "tool": step.tool, "result_hash": action_hash(result)})
        _release(db, run)
    except Exception as exc:
        db.rollback()
        run = db.get(Run, run.id)
        step = db.get(Step, step.id)
        step.status = "FAILED"
        _fail(db, run, str(exc), "STEP_FAILED")


def _execute_email(db: Session, run: Run, step: Step) -> None:
    payload = _email_payload(run, step)
    digest = action_hash(payload)
    approval = db.execute(select(Approval).where(Approval.step_id == step.id).order_by(Approval.expires_at.desc())).scalars().first()
    if approval is None:
        approval = Approval(
            run_id=run.id, step_id=step.id, action_hash=digest, payload=payload,
            expected_state_version=run.state_version + 1,
            expires_at=utcnow() + timedelta(hours=24),
        )
        db.add(approval)
        db.flush()
        run.status = "AWAITING_APPROVAL"
        run.state_version += 1
        add_event(db, run.id, "APPROVAL_REQUESTED", "worker", {"approval_id": approval.id, "action_hash": digest})
        _release(db, run)
        return
    existing = db.execute(select(Delivery).where(Delivery.action_hash == digest)).scalar_one_or_none()
    if existing is not None:
        if existing.status == "SENT":
            step.status = "COMPLETED"
            step.result = {"receipt": existing.receipt, "mode": existing.mode}
            run.status = "COMPLETED"
            run.state_version += 1
            add_event(db, run.id, "RUN_COMPLETED", "worker", {"receipt": existing.receipt})
            _release(db, run)
        else:
            run.status = "DELIVERY_UNCERTAIN"
            run.error = "A delivery attempt began, but its outcome is unknown. Check the provider before retrying."
            add_event(db, run.id, "DELIVERY_UNCERTAIN", "worker", {"delivery_id": existing.id})
            _release(db, run)
        return
    if approval.status != "APPROVED" or approval.consumed or approval.action_hash != digest or action_hash(approval.payload) != digest:
        _fail(db, run, "Delivery requires a current approval for these exact arguments")
        return
    if approval.expires_at.replace(tzinfo=None) <= utcnow().replace(tzinfo=None):
        _fail(db, run, "Approval expired before delivery")
        return
    try:
        validate_delivery(payload["recipient"])
    except ValueError as exc:
        _fail(db, run, str(exc))
        return
    delivery = Delivery(
        run_id=run.id, action_hash=digest, mode=settings.delivery_mode, status="SENDING",
        recipient=payload["recipient"], subject=payload["subject"], body=payload["body"],
    )
    db.add(delivery)
    db.flush()
    approval.consumed = True
    step.status = "RUNNING"
    step.started_at = utcnow()
    add_event(db, run.id, "DELIVERY_STARTED", "worker", {"delivery_id": delivery.id, "action_hash": digest})
    db.commit()
    try:
        receipt = send_email(payload["recipient"], payload["subject"], payload["body"])
        delivery.status = "SENT"
        delivery.receipt = f"{receipt}-{delivery.id[:8]}" if settings.delivery_mode == "demo" else receipt
        step.status = "COMPLETED"
        step.result = {"receipt": delivery.receipt, "mode": settings.delivery_mode}
        step.finished_at = utcnow()
        run.status = "COMPLETED"
        run.state_version += 1
        add_event(db, run.id, "DELIVERY_COMPLETED", "provider", {"receipt": delivery.receipt, "mode": settings.delivery_mode})
        add_event(db, run.id, "RUN_COMPLETED", "worker")
        _release(db, run)
    except Exception as exc:
        db.rollback()
        run = db.get(Run, run.id)
        delivery = db.get(Delivery, delivery.id)
        delivery.status = "UNKNOWN"
        run.status = "DELIVERY_UNCERTAIN"
        run.error = f"Delivery outcome is unknown: {exc}"[:1000]
        run.state_version += 1
        add_event(db, run.id, "DELIVERY_UNCERTAIN", "worker", {"reason": run.error})
        _release(db, run)


def run_worker_once(owner: str | None = None) -> bool:
    with SessionLocal() as db:
        run = _claim_run(db, owner or str(uuid4()))
        if run is None:
            return False
        if run.status in ("CREATED", "PLANNING"):
            _plan(db, run)
        else:
            _execute(db, run)
        return True


def worker_loop(stop: threading.Event) -> None:
    owner = str(uuid4())
    while not stop.is_set():
        try:
            if not run_worker_once(owner):
                stop.wait(0.7)
        except Exception as exc:
            print(f"Worker error: {exc}", flush=True)
            stop.wait(1.5)


def serialize_run(db: Session, run: Run) -> dict:
    steps = db.execute(select(Step).where(Step.run_id == run.id).order_by(Step.ordinal)).scalars().all()
    approval = db.execute(select(Approval).where(Approval.run_id == run.id).order_by(Approval.expires_at.desc())).scalars().first()
    events = db.execute(select(AuditEvent).where(AuditEvent.run_id == run.id).order_by(AuditEvent.sequence)).scalars().all()
    delivery = db.execute(select(Delivery).where(Delivery.run_id == run.id)).scalar_one_or_none()
    return {
        "id": run.id, "goal": run.goal, "recipient": run.recipient, "source_urls": run.source_urls,
        "status": run.status, "state_version": run.state_version, "created_at": run.created_at.isoformat(),
        "report": run.report, "error": run.error, "delivery_mode": settings.delivery_mode,
        "plan": run.plan,
        "steps": [{"id": s.id, "name": s.name, "tool": s.tool, "status": s.status, "result": s.result} for s in steps],
        "approval": None if approval is None else {
            "id": approval.id, "status": approval.status, "action_hash": approval.action_hash,
            "payload": approval.payload, "expires_at": approval.expires_at.isoformat(),
            "reason": approval.reason,
        },
        "delivery": None if delivery is None else {"status": delivery.status, "receipt": delivery.receipt, "mode": delivery.mode},
        "events": [{"sequence": e.sequence, "type": e.event_type, "actor": e.actor, "payload": e.payload, "created_at": e.created_at.isoformat()} for e in events],
    }
