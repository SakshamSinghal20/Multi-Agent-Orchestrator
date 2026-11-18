"""Self-service sign-up and Google sign-in against the real API and database; only Google's token endpoint is faked."""
import base64
import json
import time
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import auth
from app.main import app


@pytest.fixture(autouse=True)
def accounts_mode(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "accounts")
    monkeypatch.setenv("AUTH_LOGIN_ATTEMPTS", "1000")


def browser():
    return TestClient(app, client=(f"198.51.100.{uuid.uuid4().int % 250}", 1), headers={"Origin": "http://testserver"},
                      follow_redirects=False)


def email():
    return f"user{uuid.uuid4().hex[:10]}@example.com"


def test_signup_creates_a_signed_in_unverified_account_and_rejects_bad_input(db):
    client, address = browser(), email()
    created = client.post("/api/v1/auth/signup", json={"email": address.upper(), "password": "correct horse battery", "name": "Asha"})
    assert created.status_code == 201, created.text
    assert client.get("/api/v1/auth/me").json() == {"username": address, "name": "Asha", "mode": "accounts"}
    account = db.scalar(select(auth.Account).where(auth.Account.username == address))
    assert account.email_verified is False and account.password_hash.startswith("pbkdf2_sha256$")

    again = browser().post("/api/v1/auth/signup", json={"email": address, "password": "another long password"})
    assert again.status_code == 409
    assert browser().post("/api/v1/auth/signup", json={"email": email(), "password": "short"}).status_code == 422
    assert browser().post("/api/v1/auth/signup", json={"email": "not-an-email", "password": "long enough password"}).status_code == 422
    signin = browser().post("/api/v1/auth/login", json={"username": address, "password": "correct horse battery"})
    assert signin.status_code == 200


def test_signup_needs_same_origin_and_accounts_mode(monkeypatch):
    stranger = TestClient(app, headers={"Origin": "https://evil.example"})
    assert stranger.post("/api/v1/auth/signup", json={"email": email(), "password": "correct horse battery"}).status_code == 403
    monkeypatch.setenv("AUTH_MODE", "local")
    assert browser().post("/api/v1/auth/signup", json={"email": email(), "password": "correct horse battery"}).status_code == 409


def id_token(**claims):
    part = lambda data: base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    return f"{part({'alg': 'RS256'})}.{part(claims)}.signature"


@pytest.fixture
def google(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-123")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret-456")
    sent = {}

    def post(url, data, timeout):
        sent.update(url=url, data=data)
        class Reply:
            def raise_for_status(self):
                pass
            def json(self):
                return {"id_token": sent["token"]}
        return Reply()
    monkeypatch.setattr(auth.httpx, "post", post)
    return sent


def start(client):
    """Returns the state and nonce Google would echo back, as the browser's redirect to Google carries them."""
    response = client.get("/api/v1/auth/google/start")
    assert response.status_code == 302
    target = urlsplit(response.headers["location"])
    query = {k: v[0] for k, v in parse_qs(target.query).items()}
    assert target.netloc == "accounts.google.com" and query["client_id"] == "client-123"
    assert query["code_challenge_method"] == "S256" and query["redirect_uri"].endswith("/api/v1/auth/google/callback")
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/api/v1/auth/google" in cookie
    return query


def claims(query, **extra):
    return {"iss": "https://accounts.google.com", "aud": "client-123", "exp": time.time() + 300,
            "nonce": query["nonce"], "sub": "google-" + uuid.uuid4().hex, "email": email(), "email_verified": True,
            "name": "Ravi", **extra}


def test_google_config_is_public_and_reflects_settings(google):
    assert TestClient(app).get("/api/v1/auth/config").json() == {"mode": "accounts", "google": True}


def test_google_sign_in_creates_a_verified_account_with_pkce(google, db):
    client = browser()
    query = start(client)
    identity = claims(query)
    google["token"] = id_token(**identity)
    response = client.get("/api/v1/auth/google/callback", params={"code": "abc", "state": query["state"]})
    assert response.status_code == 302 and response.headers["location"] == "/chat"
    assert google["data"]["code_verifier"] and google["data"]["redirect_uri"] == query["redirect_uri"]
    assert client.get("/api/v1/auth/me").json() == {"username": identity["email"], "name": "Ravi", "mode": "accounts"}
    account = db.scalar(select(auth.Account).where(auth.Account.google_sub == identity["sub"]))
    assert account.email_verified and account.password_hash is None
    # A Google-only account has no password to guess.
    attempt = browser().post("/api/v1/auth/login", json={"username": identity["email"], "password": "anything at all"})
    assert attempt.status_code == 401


@pytest.mark.parametrize("bad", [{"aud": "someone-else"}, {"iss": "https://evil.example"}, {"exp": 1},
                                 {"nonce": "replayed"}, {"email_verified": False}])
def test_google_rejects_tokens_that_fail_verification(google, bad):
    client = browser()
    query = start(client)
    google["token"] = id_token(**claims(query, **bad))
    response = client.get("/api/v1/auth/google/callback", params={"code": "abc", "state": query["state"]})
    assert response.headers["location"] == "/login?auth_error=google"
    assert client.get("/api/v1/auth/me").status_code == 401


def test_google_callback_rejects_a_forged_state(google):
    client = browser()
    query = start(client)
    google["token"] = id_token(**claims(query))
    response = client.get("/api/v1/auth/google/callback", params={"code": "abc", "state": "attacker"})
    assert response.headers["location"] == "/login?auth_error=google"
    assert "url" not in google  # no code exchange without a matching state
    assert browser().get("/api/v1/auth/google/callback", params={"code": "abc", "state": query["state"]}).headers[
        "location"] == "/login?auth_error=google"  # a browser without the cookie can't finish someone else's flow


def test_google_takes_back_an_address_someone_registered_without_owning(google, db):
    address = email()
    squatter = browser()
    assert squatter.post("/api/v1/auth/signup", json={"email": address, "password": "squatter password"}).status_code == 201
    owner = browser()
    query = start(owner)
    google["token"] = id_token(**claims(query, email=address))
    owner.get("/api/v1/auth/google/callback", params={"code": "abc", "state": query["state"]})
    assert owner.get("/api/v1/auth/me").json()["username"] == address
    assert squatter.get("/api/v1/auth/me").status_code == 401  # the squatter's session was revoked
    again = browser().post("/api/v1/auth/login", json={"username": address, "password": "squatter password"})
    assert again.status_code == 401  # and the unproven password no longer works


def test_google_start_is_hidden_until_configured(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    assert TestClient(app).get("/api/v1/auth/config").json()["google"] is False
    assert browser().get("/api/v1/auth/google/start").status_code == 404


def test_google_won_t_relink_an_address_to_a_different_google_identity(google):
    first = browser()
    query = start(first)
    identity = claims(query)
    google["token"] = id_token(**identity)
    first.get("/api/v1/auth/google/callback", params={"code": "abc", "state": query["state"]})

    other = browser()
    query = start(other)
    google["token"] = id_token(**claims(query, email=identity["email"], sub="another-google-user"))
    response = other.get("/api/v1/auth/google/callback", params={"code": "abc", "state": query["state"]})
    assert response.headers["location"] == "/login?auth_error=google"
    assert other.get("/api/v1/auth/me").status_code == 401
