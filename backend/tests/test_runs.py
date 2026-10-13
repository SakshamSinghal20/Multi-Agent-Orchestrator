import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db import AuditEvent, Run, engine
from app.runs import IllegalTransition, RunNotFound, StaleVersion, create_run, transition
from app.schemas import TRANSITIONS, RunStatus

S = RunStatus


def events(db, run_id):
    return db.execute(select(AuditEvent).where(AuditEvent.run_id == run_id).order_by(AuditEvent.sequence)).scalars().all()


def move(db, run, to):
    return transition(db, run.id, to, expected_version=run.state_version, event_type=f"TO_{to}", actor="test")


def test_every_status_has_a_transition_entry():
    assert set(TRANSITIONS) == set(RunStatus)


def test_create_run_starts_created_with_one_event(db):
    run = create_run(db, "Summarise three pages")
    assert (run.status, run.state_version, run.owner) == ("CREATED", 1, "local")
    [event] = events(db, run.id)
    assert event.event_type == "RUN_CREATED"
    assert event.payload == {"goal": "Summarise three pages", "owner": "local", "to": "CREATED", "version": 1}


def test_legal_transition_bumps_version_and_logs_event(db):
    run = create_run(db, "a goal")
    run = move(db, run, S.PLANNING)
    assert (run.status, run.state_version) == ("PLANNING", 2)
    assert events(db, run.id)[-1].payload == {"from": "CREATED", "to": "PLANNING", "version": 2}


def test_full_happy_path_is_legal(db):
    run = create_run(db, "a goal")
    for to in (S.PLANNING, S.PLAN_READY, S.EXECUTING, S.COMPLETED):
        run = move(db, run, to)
    assert (run.status, run.state_version) == ("COMPLETED", 5)
    assert [e.event_type for e in events(db, run.id)] == [
        "RUN_CREATED", "TO_PLANNING", "TO_PLAN_READY", "TO_EXECUTING", "TO_COMPLETED",
    ]


def test_illegal_transition_raises_and_changes_nothing(db):
    run = create_run(db, "a goal")
    with pytest.raises(IllegalTransition):
        move(db, run, S.COMPLETED)
    fresh = db.get(Run, run.id, populate_existing=True)
    assert (fresh.status, fresh.state_version) == ("CREATED", 1)
    assert len(events(db, run.id)) == 1


def test_stale_version_raises_and_changes_nothing(db):
    run = create_run(db, "a goal")
    move(db, run, S.PLANNING)
    with pytest.raises(StaleVersion):
        transition(db, run.id, S.ABORTED, expected_version=1, event_type="ABORT", actor="test")
    assert db.get(Run, run.id, populate_existing=True).status == "PLANNING"


@pytest.mark.parametrize("terminal", [s for s, targets in TRANSITIONS.items() if not targets])
def test_terminal_status_cannot_move(db, terminal):
    assert not TRANSITIONS[terminal]
    run = create_run(db, "a goal")
    with db.begin():  # put the run straight into the terminal status for this test
        db.execute(text("UPDATE runs SET status = :s WHERE id = :id"), {"s": terminal.value, "id": run.id})
    for to in RunStatus:
        with pytest.raises(IllegalTransition):
            transition(db, run.id, to, expected_version=1, event_type="X", actor="test")


def test_unknown_run_raises(db):
    import uuid

    with pytest.raises(RunNotFound):
        transition(db, uuid.uuid4(), S.PLANNING, expected_version=1, event_type="X", actor="test")


def test_database_rejects_unknown_status(db):
    run = create_run(db, "a goal")
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text("UPDATE runs SET status = 'BOGUS' WHERE id = :id"), {"id": run.id})


@pytest.mark.parametrize("statement", [
    "UPDATE audit_events SET actor = 'someone-else'",
    "DELETE FROM audit_events",
    "TRUNCATE audit_events",
])
def test_audit_events_are_append_only(db, statement):
    create_run(db, "a goal")
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
        conn.execute(text(statement))
