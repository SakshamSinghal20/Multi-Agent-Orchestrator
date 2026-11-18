"""Optional account boundary; local mode retains the single-operator workflow.

Bootstrap an account with ``python -m app.auth``. Credentials are prompted and
are never accepted as command-line arguments. Sessions contain opaque random
tokens; only their SHA-256 digest is persisted.
"""
import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

import httpx
from anyio import to_thread
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Text, delete, func, select
from sqlalchemy.dialects.postgresql import UUID, insert
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, ChatTurn, MessageUsage, Run, SessionLocal

COOKIE_NAME = "orchestrator_session"
PASSWORD_ITERATIONS = 600_000
_owner: ContextVar[str] = ContextVar("request_owner", default="local")
_username: ContextVar[str | None] = ContextVar("request_username", default=None)
router = APIRouter(prefix="/api/v1/auth")


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(Text, unique=True)  # the sign-in name: an email for self-service accounts
    password_hash: Mapped[str | None] = mapped_column(Text)  # None for Google-only accounts
    google_sub: Mapped[str | None] = mapped_column(Text, unique=True)
    name: Mapped[str | None] = mapped_column(Text)
    email_verified: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AccountSession(Base):
    __tablename__ = "account_sessions"
    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LoginLimit(Base):
    __tablename__ = "auth_login_limits"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer)
    window_started: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def auth_mode():
    mode = os.environ.get("AUTH_MODE", "local").strip().lower()
    if mode not in {"local", "accounts"}:
        raise RuntimeError("AUTH_MODE must be local or accounts")
    return mode


def limit(name, default):
    value = int(os.environ.get(name, str(default)))
    if value < 1:
        raise RuntimeError(f"{name} must be positive")
    return value


def current_owner():
    return _owner.get()


def require_run_owner(run):
    if run is None or run.owner != current_owner():
        raise HTTPException(404, "Run not found")
    return run


def password_hash(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt}${digest.hex()}"


def verify_password(password, encoded):
    try:
        algorithm, rounds, salt, expected = encoded.split("$")
        if algorithm != "pbkdf2_sha256" or not 100_000 <= int(rounds) <= 2_000_000:
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(digest.hex(), expected)
    except (ValueError, TypeError):
        return False


def create_account(username, password):
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{3,64}", username):
        raise ValueError("Username must contain 3–64 letters, numbers, dots, dashes or underscores")
    if not 12 <= len(password) <= 1024:
        raise ValueError("Password must contain 12–1024 characters")
    with SessionLocal() as db:
        account = Account(username=username, password_hash=password_hash(password))
        db.add(account)
        db.commit()
        return account


EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+")


def register(email, password, name=None):
    """Self-service sign-up. The email becomes the sign-in name; it stays unverified until Google proves it."""
    email = email.strip().lower()
    if len(email) > 254 or not EMAIL.fullmatch(email):
        raise ValueError("Enter a valid email address")
    if not 12 <= len(password) <= 1024:
        raise ValueError("Password must contain 12–1024 characters")
    with SessionLocal() as db:
        if db.scalar(select(Account.id).where(Account.username == email)):
            raise ValueError("An account with this email already exists; sign in instead")
        account = Account(username=email, password_hash=password_hash(password), name=(name or "").strip()[:100] or None)
        db.add(account)
        db.commit()
        return account


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session_identity(token):
    if not token or len(token) > 200:
        return None
    with SessionLocal() as db:
        row = db.execute(select(Account.id, Account.username).join(AccountSession)
            .where(AccountSession.token_hash == token_digest(token), AccountSession.expires_at > func.now())).first()
        return (f"account:{row.id}", row.username) if row else None


def _account_lock(db):
    if auth_mode() != "accounts":
        return False
    owner = current_owner()
    if not owner.startswith("account:"):
        raise HTTPException(401, "Sign in required")
    account = db.scalar(select(Account).where(Account.id == uuid.UUID(owner[8:])).with_for_update())
    if account is None:
        raise HTTPException(401, "Sign in required")
    return True


def enforce_run_limit(db):
    """Call in the creating transaction so concurrent submissions share a quota."""
    if not _account_lock(db):
        return
    count = db.scalar(select(func.count()).select_from(Run).where(
        Run.owner == current_owner(), Run.created_at >= func.date_trunc("day", func.now())))
    if count >= limit("AUTH_DAILY_RUN_LIMIT", 20):
        raise HTTPException(429, "Daily research limit reached; try again tomorrow")


def enforce_chat_limit(db, run_id):
    if not _account_lock(db):
        return
    per_run = db.scalar(select(func.count()).select_from(ChatTurn).where(ChatTurn.run_id == run_id))
    per_day = db.scalar(select(func.count()).select_from(ChatTurn).join(Run).where(
        Run.owner == current_owner(), ChatTurn.created_at >= func.date_trunc("day", func.now())))
    if per_run >= limit("AUTH_RUN_CHAT_LIMIT", 40) or per_day >= limit("AUTH_DAILY_CHAT_LIMIT", 100):
        raise HTTPException(429, "Follow-up limit reached")


def enforce_message_limit(db):
    """Daily assistant messages per account; call in the transaction that saves the message."""
    if not _account_lock(db):
        return
    used = db.scalar(select(MessageUsage.messages).where(
        MessageUsage.owner == current_owner(), MessageUsage.day == func.current_date())) or 0
    if used >= limit("AUTH_DAILY_MESSAGE_LIMIT", 200):
        raise HTTPException(429, "Daily message limit reached; try again tomorrow")
    db.execute(insert(MessageUsage).values(owner=current_owner(), day=func.current_date(), messages=1)
               .on_conflict_do_update(index_elements=["owner", "day"], set_={"messages": MessageUsage.messages + 1}))


def _same_origin(request):
    origin = request.headers.get("origin")
    if not origin or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        return False
    try:
        parsed = urlsplit(origin)
        return (parsed.scheme, parsed.netloc) == (request.url.scheme, request.url.netloc) and parsed.path in {"", "/"}
    except ValueError:
        return False


class AuthMiddleware:
    """Pure ASGI preserves identity into FastAPI's synchronous threadpool routes."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith("/api/v1"):
            return await self.app(scope, receive, send)
        request = Request(scope)
        mode = auth_mode()
        identity = ("local", "local") if mode == "local" else await to_thread.run_sync(
            session_identity, request.cookies.get(COOKIE_NAME))
        path = scope["path"].rstrip("/")
        public = path in {"/api/v1/auth/login", "/api/v1/auth/me", "/api/v1/auth/signup", "/api/v1/auth/config",
                          "/api/v1/auth/google/start", "/api/v1/auth/google/callback"}
        status, message = None, None
        if mode == "accounts" and not identity and not public:
            status, message = 401, "Sign in required"
        elif mode == "accounts" and request.method not in {"GET", "HEAD", "OPTIONS"} and not _same_origin(request):
            status, message = 403, "A same-origin request is required"
        if status:
            response = JSONResponse({"error": {"code": "UNAUTHORIZED" if status == 401 else "FORBIDDEN",
                "message": message, "request_id": scope.get("state", {}).get("request_id"), "details": {}}}, status_code=status)
            return await response(scope, receive, send)
        owner_token = _owner.set(identity[0] if identity else "anonymous")
        username_token = _username.set(identity[1] if identity else None)
        try:
            await self.app(scope, receive, send)
        finally:
            _owner.reset(owner_token)
            _username.reset(username_token)


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=254)  # a username or a sign-up email
    password: str = Field(min_length=1, max_length=1024)


class SignupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1024)
    name: str | None = Field(default=None, max_length=100)


def reserve_login_attempt(request):
    # One persistent bucket per source IP; username changes cannot bypass it.
    key = token_digest(request.client.host if request.client else "unknown")
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.execute(insert(LoginLimit).values(key=key, attempts=0, window_started=now).on_conflict_do_nothing())
        bucket = db.scalar(select(LoginLimit).where(LoginLimit.key == key).with_for_update())
        if bucket.window_started <= now - timedelta(minutes=15):
            bucket.attempts, bucket.window_started = 0, now
        if bucket.attempts >= limit("AUTH_LOGIN_ATTEMPTS", 30):
            raise HTTPException(429, "Too many sign-in attempts; try again in 15 minutes")
        bucket.attempts += 1
        db.commit()


def secure_cookies():
    return os.environ.get("AUTH_COOKIE_SECURE", "false").lower() in {"true", "1", "yes"}


def start_session(db, account, request, response):
    """Replaces the browser's previous session, if any, with a fresh one, and commits."""
    token = secrets.token_urlsafe(32)
    seconds = limit("AUTH_SESSION_HOURS", 24) * 3600
    db.execute(delete(AccountSession).where(AccountSession.expires_at <= func.now()))
    old = request.cookies.get(COOKIE_NAME)
    if old:
        db.execute(delete(AccountSession).where(AccountSession.token_hash == token_digest(old)))
    db.add(AccountSession(token_hash=token_digest(token), account_id=account.id,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=seconds)))
    db.commit()
    response.set_cookie(COOKIE_NAME, token, httponly=True, samesite="strict", max_age=seconds,
                        secure=secure_cookies(), path="/")
    response.headers["Cache-Control"] = "no-store"


def account_out(account):
    return {"username": account.username, "name": account.name, "mode": "accounts"}


@router.get("/config")
def config():
    """What the sign-in page can offer; public so it can render before sign-in."""
    return {"mode": auth_mode(), "google": bool(google_settings())}


@router.get("/me")
def me():
    if auth_mode() == "local":
        return {"username": "local", "name": None, "mode": "local"}
    if not _username.get():
        raise HTTPException(401, "Sign in required")
    with SessionLocal() as db:
        return account_out(db.get(Account, uuid.UUID(current_owner()[8:])))


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    if auth_mode() != "accounts":
        raise HTTPException(409, "Account sign-in is disabled in local mode")
    reserve_login_attempt(request)
    with SessionLocal() as db:
        account = db.scalar(select(Account).where(Account.username == body.username.strip().lower()))
        # Do equal password work for unknown usernames and Google-only accounts; do not reveal which.
        encoded = (account.password_hash if account and account.password_hash
                   else f"pbkdf2_sha256${PASSWORD_ITERATIONS}${'00'*16}${'00'*32}")
        if not verify_password(body.password, encoded) or account is None or account.password_hash is None:
            raise HTTPException(401, "Invalid email or password")
        start_session(db, account, request, response)
        return account_out(account)


@router.post("/signup", status_code=201)
def signup(body: SignupIn, request: Request, response: Response):
    if auth_mode() != "accounts":
        raise HTTPException(409, "Sign-up is disabled in local mode")
    reserve_login_attempt(request)
    try:
        account = register(body.email, body.password, body.name)
    except ValueError as exc:
        raise HTTPException(409 if "exists" in str(exc) else 422, str(exc)) from exc
    with SessionLocal() as db:
        start_session(db, account, request, response)
    return account_out(account)


# --- Google sign-in: OAuth 2.0 authorization code flow with PKCE, talking to Google directly ---

GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
OAUTH_COOKIE = "orchestrator_oauth"
OAUTH_PATH = "/api/v1/auth/google"


def google_settings():
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    return (client_id, secret) if client_id and secret else None


def google_redirect_uri(request):
    return os.environ.get("GOOGLE_REDIRECT_URI", "").strip() or str(request.url_for("google_callback"))


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@router.get("/google/start")
def google_start(request: Request):
    if auth_mode() != "accounts" or not (google := google_settings()):
        raise HTTPException(404, "Google sign-in is not configured")
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    query = urlencode({"client_id": google[0], "redirect_uri": google_redirect_uri(request), "response_type": "code",
                       "scope": "openid email profile", "state": state, "nonce": nonce, "prompt": "select_account",
                       "code_challenge": b64url(hashlib.sha256(verifier.encode()).digest()),
                       "code_challenge_method": "S256"})
    response = RedirectResponse(f"{GOOGLE_AUTH}?{query}", status_code=302)
    # Lax, not Strict: the callback arrives as a top-level navigation from Google, which Strict cookies skip.
    response.set_cookie(OAUTH_COOKIE, f"{state}.{nonce}.{verifier}", max_age=600, httponly=True, samesite="lax",
                        secure=secure_cookies(), path=OAUTH_PATH)
    return response


def google_identity(code, verifier, nonce, redirect_uri):
    """Exchanges the code and returns the ID token's claims. The token comes straight from Google's token endpoint
    over TLS, so OpenID Connect lets TLS stand in for the signature check (Core 1.0, 3.1.3.7); the issuer,
    audience, expiry and nonce are still checked."""
    client_id, secret = google_settings() or ("", "")
    reply = httpx.post(GOOGLE_TOKEN, timeout=10, data={
        "code": code, "client_id": client_id, "client_secret": secret, "redirect_uri": redirect_uri,
        "grant_type": "authorization_code", "code_verifier": verifier})
    reply.raise_for_status()
    payload = reply.json()["id_token"].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if (claims.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}
            or claims.get("aud") != client_id or float(claims.get("exp", 0)) < time.time()
            or not hmac.compare_digest(str(claims.get("nonce", "")), nonce)
            or claims.get("email_verified") is not True or not claims.get("sub") or not claims.get("email")):
        raise ValueError("Google returned an ID token that failed verification")
    return claims


def google_account(db, sub, email, name):
    account = db.scalar(select(Account).where(Account.google_sub == sub).with_for_update())
    if account:
        return account
    account = db.scalar(select(Account).where(Account.username == email).with_for_update())
    if account is None:
        account = Account(username=email, google_sub=sub, name=name, email_verified=True)
        db.add(account)
    elif account.google_sub:
        return None  # the address is already linked to a different Google identity (e.g. a reassigned address)
    else:
        if not account.email_verified:
            # Anyone could have registered this address without owning it. Google just proved the real owner,
            # so the unproven password and its sessions stop working (account pre-hijacking).
            account.password_hash = None
            db.execute(delete(AccountSession).where(AccountSession.account_id == account.id))
        account.google_sub, account.email_verified = sub, True
        account.name = account.name or name
    db.flush()
    return account


@router.get("/google/callback", name="google_callback")
def google_callback(request: Request, code: str = "", state: str = ""):
    failed = RedirectResponse("/login?auth_error=google", status_code=302)
    failed.delete_cookie(OAUTH_COOKIE, path=OAUTH_PATH)
    if auth_mode() != "accounts" or not google_settings():
        return failed
    saved = request.cookies.get(OAUTH_COOKIE, "").split(".")
    if len(saved) != 3 or not code or not hmac.compare_digest(saved[0], state):
        return failed
    reserve_login_attempt(request)
    try:
        claims = google_identity(code, saved[2], saved[1], google_redirect_uri(request))
    except (httpx.HTTPError, KeyError, IndexError, ValueError):
        return failed
    response = RedirectResponse("/chat", status_code=302)
    response.delete_cookie(OAUTH_COOKIE, path=OAUTH_PATH)
    with SessionLocal() as db:
        account = google_account(db, claims["sub"], claims["email"].strip().lower(), (claims.get("name") or "")[:100] or None)
        if account is None:
            return failed
        start_session(db, account, request, response)
    return response


@router.post("/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        with SessionLocal() as db:
            db.execute(delete(AccountSession).where(AccountSession.token_hash == token_digest(token)))
            db.commit()
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="strict")
    return {"signed_out": True}


def bootstrap():
    username = input("Username: ")
    password = getpass.getpass("Password (at least 12 characters): ")
    if password != getpass.getpass("Confirm password: "):
        raise SystemExit("Passwords do not match")
    try:
        account = create_account(username, password)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"Created account {account.username}")


if __name__ == "__main__":
    import sys
    if len(sys.argv) != 1:
        raise SystemExit("Credentials must be entered at the prompts; arguments are not supported")
    bootstrap()
