import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import AuditEvent, Run
from app.main import app
from app.runs import transition
from app.schemas import RunStatus

client = TestClient(app)


def run_count(db):
    return db.scalar(select(func.count()).select_from(Run))


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == code
    assert error["request_id"] == response.headers["X-Request-ID"]
    return error


def test_post_run_creates_row_and_event(db):
    response = client.post("/api/v1/runs", json={"goal": "  Echo hello, then echo world.  "})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["goal"] == "Echo hello, then echo world."  # trimmed
    assert (body["status"], body["state_version"], body["owner"], body["error"]) == ("CREATED", 1, "local", None)
    assert body["created_at"] and body["updated_at"]

    run = db.get(Run, uuid.UUID(body["id"]))
    assert run.status == "CREATED"
    events = db.execute(select(AuditEvent).where(AuditEvent.run_id == run.id)).scalars().all()
    assert [e.event_type for e in events] == ["RUN_CREATED"]


@pytest.mark.parametrize("body", [
    {"goal": ""},
    {"goal": "           "},
    {"goal": "too short"},
    {"goal": "x" * 2001},
    {},
    {"goal": "a perfectly fine goal", "unexpected": 1},
])
def test_invalid_goal_is_422_and_creates_nothing(db, body):
    before = run_count(db)
    error = assert_error(client.post("/api/v1/runs", json=body), 422, "VALIDATION_ERROR")
    assert error["details"]["fields"]
    assert run_count(db) == before


def test_get_run_and_unknown_run():
    created = client.post("/api/v1/runs", json={"goal": "Echo something useful"}).json()
    fetched = client.get(f"/api/v1/runs/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == created

    assert_error(client.get(f"/api/v1/runs/{uuid.uuid4()}"), 404, "NOT_FOUND")
    assert_error(client.get(f"/api/v1/runs/{uuid.uuid4()}/events"), 404, "NOT_FOUND")
    assert_error(client.get("/api/v1/runs/not-a-uuid"), 422, "VALIDATION_ERROR")


def test_events_after_sequence_returns_only_newer(db):
    created = client.post("/api/v1/runs", json={"goal": "Echo something useful"}).json()
    transition(db, uuid.UUID(created["id"]), RunStatus.PLANNING, expected_version=1, event_type="PLANNING_STARTED", actor="worker")

    all_events = client.get(f"/api/v1/runs/{created['id']}/events").json()
    assert [e["event_type"] for e in all_events] == ["RUN_CREATED", "PLANNING_STARTED"]
    assert all_events[1]["payload"] == {"from": "CREATED", "to": "PLANNING", "version": 2}

    newer = client.get(f"/api/v1/runs/{created['id']}/events", params={"after_sequence": all_events[0]["sequence"]}).json()
    assert [e["event_type"] for e in newer] == ["PLANNING_STARTED"]
    assert client.get(f"/api/v1/runs/{created['id']}/events", params={"after_sequence": newer[0]["sequence"]}).json() == []
    assert client.get(f"/api/v1/runs/{created['id']}", ).json()["state_version"] == 2


def test_index_page_and_request_id_header():
    response = client.get("/research")
    assert response.status_code == 200
    assert "Brief the team" in response.text
    assert response.headers["X-Request-ID"].startswith("req_")


def test_app_pages_are_served_by_the_app_and_unknown_api_paths_stay_404():
    # The browser routes /login, /signup and /chat/<id>; a refresh or pasted link must still get the app.
    for path in ("/login", "/signup", "/chat", "/chat/7d1f6a1e-0000-4000-8000-000000000000", "/somewhere-else"):
        response = client.get(path)
        assert response.headers["content-type"].startswith("text/html"), path
    for path in ("/api/v1/no-such-thing", "/assets/no-such-file.js"):
        response = client.get(path)
        assert response.status_code == 404 and response.headers["content-type"].startswith("application/json"), path
