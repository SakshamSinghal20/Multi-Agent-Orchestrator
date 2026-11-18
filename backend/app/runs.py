"""Every change to a run's status goes through transition(). Nothing else writes runs.status."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import AuditEvent, Run
from app.schemas import TRANSITIONS, RunStatus


class RunNotFound(LookupError):
    pass


class IllegalTransition(ValueError):
    pass


class StaleVersion(ValueError):
    pass


def append_event(db: Session, run_id: uuid.UUID, event_type: str, actor: str, payload: dict | None = None) -> None:
    db.add(AuditEvent(run_id=run_id, event_type=event_type, actor=actor, payload=payload or {}))


def create_run(db: Session, goal: str, owner: str = "local", context: dict | None = None) -> Run:
    run = Run(goal=goal, owner=owner, status=RunStatus.CREATED.value, state_version=1, context=context or {})
    db.add(run)
    db.flush()  # assigns run.id so the event can reference it
    append_event(db, run.id, "RUN_CREATED", "operator", {"goal": goal, "owner": owner, "to": run.status, "version": 1})
    db.commit()
    return run


def transition(
    db: Session,
    run_id: uuid.UUID,
    to: RunStatus,
    *,
    expected_version: int,
    event_type: str,
    actor: str,
    payload: dict | None = None,
    error: str | None = None,
    fields: dict | None = None,
    commit: bool = True,
) -> Run:
    """Move a run to `to` and record why, in one transaction. Raises and changes nothing on any check failure."""
    to = RunStatus(to)
    try:
        run = db.execute(
            select(Run).where(Run.id == run_id).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if run is None:
            raise RunNotFound(f"Run {run_id} not found")
        current = RunStatus(run.status)
        if run.state_version != expected_version:
            raise StaleVersion(f"Run {run_id} is at version {run.state_version}, not {expected_version}")
        if to not in TRANSITIONS[current]:
            raise IllegalTransition(f"Run {run_id} cannot move from {current} to {to}")
        run.status = to.value
        run.state_version += 1
        if error is not None:
            run.error = error
        for name, value in (fields or {}).items():
            if name != "plan_version":
                raise ValueError(f"Unsupported transition field {name}")
            setattr(run, name, value)
        append_event(db, run.id, event_type, actor, {
            **(payload or {}), "from": current.value, "to": to.value, "version": run.state_version,
        })
        if not TRANSITIONS[to] and (run.context or {}).get("chat_id"):
            # A Deep mode run from a chat: its outcome goes into its chat message with this last status change.
            from app.assistant.deep_agent import deliver  # imported here: the assistant builds on this module
            deliver(db, run)
        if commit:
            db.commit()
    except Exception:
        db.rollback()  # releases the row lock
        raise
    return run
