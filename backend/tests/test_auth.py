"""Real API and database checks for account sessions and owner isolation."""
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.main import app
from app.db import ChatTurn, Plan, Run


def test_account_mode_protects_api_before_body_validation(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "accounts")
    client = TestClient(app)
    assert client.post("/api/v1/runs", json={}).status_code == 401
    assert client.get("/api/v1/preferences").status_code == 401
    assert client.get("/api/v1/auth/me").status_code == 401


@pytest.fixture
def accounts(monkeypatch):
    from app.auth import create_account
    monkeypatch.setenv("AUTH_MODE", "accounts")
    # Separate usernames and clients ensure neither sessions nor profiles leak.
    people = []
    for label in ("alice", "bob"):
        username = label + uuid.uuid4().hex
        account = create_account(username, "correct horse battery staple")
        client = TestClient(app, headers={"Origin": "http://testserver"})
        result = client.post("/api/v1/auth/login", json={"username": username, "password": "correct horse battery staple"})
        assert result.status_code == 200, result.text
        people.append((account, client, result))
    return people


def test_login_persists_only_hashes_and_cookie_is_private(accounts, db):
    from app.auth import AccountSession, COOKIE_NAME, verify_password
    account, client, result = accounts[0]
    cookie = result.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    token = client.cookies[COOKIE_NAME]
    sessions = list(db.scalars(select(AccountSession).where(AccountSession.account_id == account.id)))
    assert len(sessions) == 1
    assert sessions[0].token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert token not in sessions[0].token_hash
    assert account.password_hash != "correct horse battery staple"
    assert verify_password("correct horse battery staple", account.password_hash)
    assert not verify_password("wrong password", account.password_hash)
    assert client.get("/api/v1/auth/me").json() == {"username": account.username, "name": None, "mode": "accounts"}


def test_logout_revokes_stolen_cookie_and_expired_or_forged_cookies_fail(accounts, db):
    from app.auth import AccountSession, COOKIE_NAME
    account, client, _ = accounts[0]
    token = client.cookies[COOKIE_NAME]
    replay = TestClient(app, cookies={COOKIE_NAME: token})
    assert client.post("/api/v1/auth/logout").status_code == 200
    assert replay.get("/api/v1/auth/me").status_code == 401
    other, other_client, _ = accounts[1]
    db.execute(update(AccountSession).where(AccountSession.account_id == other.id)
        .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    db.commit()
    assert other_client.get("/api/v1/preferences").status_code == 401
    forged = TestClient(app, cookies={COOKIE_NAME: "forged"})
    assert forged.get("/api/v1/preferences").status_code == 401


def test_cross_origin_and_missing_origin_cannot_mutate(accounts):
    _, client, _ = accounts[0]
    for origin in ("https://attacker.invalid", "null", "http://testserver.attacker.invalid"):
        result = client.post("/api/v1/runs", json={"goal": "Find headphones"}, headers={"Origin": origin})
        assert result.status_code == 403
    client.headers.pop("Origin")
    assert client.post("/api/v1/auth/logout").status_code == 403
    # Login is protected too, preventing an attacker from forcing their session.
    anonymous = TestClient(app)
    assert anonymous.post("/api/v1/auth/login", json={"username": "who", "password": "anything"}).status_code == 403


def test_accounts_cannot_read_or_mutate_another_users_run(accounts, db, monkeypatch):
    from app import conversation
    _, alice, _ = accounts[0]
    _, bob, _ = accounts[1]
    result = alice.post("/api/v1/runs", json={"goal": "Find headphones. Do not email."})
    assert result.status_code == 201, result.text
    run_id = result.json()["id"]
    run = db.get(Run, uuid.UUID(run_id))
    assert run.owner == f"account:{accounts[0][0].id}"
    run.status, run.plan_version = "COMPLETED", 1
    db.add(Plan(run_id=run.id, version=1, summary="Saved", model="fixture", requirements={
        "category": "headphones", "budget_inr": 5000, "uses": [], "must_haves": []}))
    db.commit()
    proposal = alice.post(f"/api/v1/runs/{run_id}/revisions", json={"expected_version": 1,
        "patch": {"budget_inr": 7000}})
    assert proposal.status_code == 201, proposal.text
    revision_id = proposal.json()["id"]
    def forbidden_model(*args, **kwargs):
        pytest.fail("Cross-owner request reached the model")
    monkeypatch.setattr(conversation, "ask_llm", forbidden_model)
    for suffix in ("", "/events", "/plan", "/metrics", "/messages", "/revisions", "/email-preview", "/stream"):
        assert bob.get(f"/api/v1/runs/{run_id}{suffix}").status_code == 404
    posts = {
        "/decision": {"expected_version": 1, "decision": "confirm"},
        "/messages": {"content": "Why?", "client_message_id": str(uuid.uuid4()), "expected_version": 1},
        "/revisions": {"expected_version": 1, "patch": {"budget_inr": 9000}},
        f"/revisions/{revision_id}/decision": {"expected_version": 1, "decision": "confirm"},
        "/cancel": {"expected_version": 1},
    }
    for suffix, body in posts.items():
        assert bob.post(f"/api/v1/runs/{run_id}{suffix}", json=body).status_code == 404, suffix
    assert db.scalar(select(func.count()).select_from(ChatTurn).where(ChatTurn.run_id == run.id)) == 0
    db.refresh(run)
    assert run.status == "COMPLETED"
    listing = bob.get("/api/v1/runs")
    assert listing.status_code == 200
    assert run_id not in str(listing.json())


def test_account_preferences_and_run_snapshots_are_private(accounts):
    _, alice, _ = accounts[0]
    _, bob, _ = accounts[1]
    saved = alice.put("/api/v1/preferences", json={"expected_version": 0, "data": {"budget_inr": 12345}})
    assert saved.status_code == 200, saved.text
    assert alice.get("/api/v1/preferences").json()["data"]["budget_inr"] == 12345
    assert bob.get("/api/v1/preferences").json()["data"]["budget_inr"] is None
    run = alice.post("/api/v1/runs", json={"goal": "Find headphones", "use_preferences": True})
    assert run.json()["context"]["preferences"]["data"]["budget_inr"] == 12345
    assert bob.delete("/api/v1/preferences?expected_version=0").status_code == 200
    assert alice.get("/api/v1/preferences").json()["data"]["budget_inr"] == 12345


def test_daily_run_limit_also_blocks_revision_children(accounts, db, monkeypatch):
    monkeypatch.setenv("AUTH_DAILY_RUN_LIMIT", "1")
    _, alice, _ = accounts[0]
    _, bob, _ = accounts[1]
    result = alice.post("/api/v1/runs", json={"goal": "Find headphones"})
    assert result.status_code == 201
    assert alice.post("/api/v1/runs", json={"goal": "Find another"}).status_code == 429
    assert bob.post("/api/v1/runs", json={"goal": "Find headphones"}).status_code == 201
    run = db.get(Run, uuid.UUID(result.json()["id"]))
    run.status, run.plan_version = "COMPLETED", 1
    db.add(Plan(run_id=run.id, version=1, summary="Saved", model="fixture", requirements={
        "category": "headphones", "budget_inr": 5000, "uses": [], "must_haves": []}))
    db.commit()
    revision = alice.post(f"/api/v1/runs/{run.id}/revisions", json={"expected_version": 1, "patch": {"budget_inr": 7000}})
    assert revision.status_code == 201
    assert alice.post(f"/api/v1/runs/{run.id}/revisions/{revision.json()['id']}/decision",
        json={"expected_version": 1, "decision": "confirm"}).status_code == 429


def test_followups_are_bounded_but_retries_remain_idempotent(accounts, monkeypatch):
    from app import conversation
    monkeypatch.setenv("AUTH_RUN_CHAT_LIMIT", "1")
    monkeypatch.setattr(conversation, "ask_llm", lambda *args: {"action": "answer"})
    _, alice, _ = accounts[0]
    result = alice.post("/api/v1/runs", json={"goal": "Find headphones"})
    url = f"/api/v1/runs/{result.json()['id']}/messages"
    message = {"content": "Why?", "client_message_id": str(uuid.uuid4()), "expected_version": 1}
    first = alice.post(url, json=message)
    assert first.status_code == 200, first.text
    assert alice.post(url, json=message).json()["id"] == first.json()["id"]
    message["client_message_id"] = str(uuid.uuid4())
    assert alice.post(url, json=message).status_code == 429


def test_login_failures_are_generic_and_rate_limited(accounts, monkeypatch):
    _, client, _ = accounts[0]
    # A separate client address isolates this throttle window from earlier tests.
    client = TestClient(app, client=("192.0.2.51", 1), headers={"Origin": "http://testserver"})
    monkeypatch.setenv("AUTH_LOGIN_ATTEMPTS", "2")
    for username in (accounts[0][0].username, "missing-user"):
        result = client.post("/api/v1/auth/login", json={"username": username, "password": "wrong"})
        assert result.status_code == 401
        assert result.json()["error"]["message"] == "Invalid email or password"
    assert client.post("/api/v1/auth/login", json={"username": "third", "password": "wrong"}).status_code == 429


def test_local_mode_preserves_single_operator_access(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "local")
    client = TestClient(app)
    assert client.get("/api/v1/auth/me").json() == {"username": "local", "name": None, "mode": "local"}
    assert client.get("/api/v1/preferences").status_code == 200


def test_stream_drops_expired_session_before_emitting_saved_events(accounts, monkeypatch):
    from app import auth
    from app.db import SessionLocal
    account, client, _ = accounts[0]
    run = client.post("/api/v1/runs", json={"goal": "Find headphones"}).json()
    original_identity = auth.session_identity
    checked = False

    def expire_after_request_authentication(token):
        nonlocal checked
        identity = original_identity(token)
        if not checked:
            checked = True
            # The request enters authenticated, but its real DB session expires
            # before the stream can emit the existing RUN_CREATED audit event.
            with SessionLocal() as db:
                db.execute(update(auth.AccountSession).where(auth.AccountSession.account_id == account.id)
                    .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
                db.commit()
        return identity

    monkeypatch.setattr(auth, "session_identity", expire_after_request_authentication)
    response = client.get(f"/api/v1/runs/{run['id']}/stream")
    assert response.status_code == 200
    assert response.text == ""
    assert client.get("/api/v1/auth/me").status_code == 401
