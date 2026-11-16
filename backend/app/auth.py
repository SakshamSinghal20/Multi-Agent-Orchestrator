"""Optional account boundary; local mode retains the single-operator workflow.

Bootstrap an account with ``python -m app.auth``. Credentials are prompted and
are never accepted as command-line arguments. Sessions contain opaque random
tokens; only their SHA-256 digest is persisted.
"""
import getpass
import hashlib
import hmac
import os
import re
import secrets
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from anyio import to_thread
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, ForeignKey, Integer, Text, delete, func, select
from sqlalchemy.dialects.postgresql import UUID, insert
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, ChatTurn, Run, SessionLocal

COOKIE_NAME = "orchestrator_session"
PASSWORD_ITERATIONS = 600_000
_owner: ContextVar[str] = ContextVar("request_owner", default="local")
_username: ContextVar[str | None] = ContextVar("request_username", default=None)
router = APIRouter(prefix="/api/v1/auth")


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(Text, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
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
        public = path in {"/api/v1/auth/login", "/api/v1/auth/me"}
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
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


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


@router.get("/me")
def me():
    if auth_mode() == "local":
        return {"username": "local", "mode": "local"}
    if not _username.get():
        raise HTTPException(401, "Sign in required")
    return {"username": _username.get(), "mode": "accounts"}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    if auth_mode() != "accounts":
        raise HTTPException(409, "Account sign-in is disabled in local mode")
    reserve_login_attempt(request)
    with SessionLocal() as db:
        account = db.scalar(select(Account).where(Account.username == body.username.strip().lower()))
        # Do equal password work for unknown usernames; do not reveal existence.
        encoded = account.password_hash if account else f"pbkdf2_sha256${PASSWORD_ITERATIONS}${'00'*16}${'00'*32}"
        if not verify_password(body.password, encoded) or account is None:
            raise HTTPException(401, "Invalid username or password")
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
            secure=os.environ.get("AUTH_COOKIE_SECURE", "false").lower() in {"true", "1", "yes"}, path="/")
        response.headers["Cache-Control"] = "no-store"
        return {"username": account.username, "mode": "accounts"}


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
