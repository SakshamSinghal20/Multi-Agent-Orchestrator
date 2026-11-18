import json
import os
import tempfile
import uuid
from pathlib import Path

from sqlalchemy.engine import make_url

# Tests get their own database, dropped and rebuilt from the migrations on every run.
# DATABASE_URL is forced to it before any app module is imported, so tests never touch the dev database.
TEST_URL = make_url(os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://orchestrator:local-dev-only@127.0.0.1:5433/orchestrator_test"
))
assert TEST_URL.database and TEST_URL.database.endswith("_test"), "Refusing to drop a database whose name does not end in _test"
os.environ["DATABASE_URL"] = TEST_URL.render_as_string(hide_password=False)
# Tests start in local mode whatever .env says (load_dotenv doesn't override); account tests switch it themselves.
os.environ["AUTH_MODE"] = "local"
# The Code agent's workspaces go to a throwaway folder, never the dev data/ folder.
os.environ["WORKSPACES_DIR"] = tempfile.mkdtemp(prefix="workspaces-")
os.environ["DOCUMENTS_DIR"] = tempfile.mkdtemp(prefix="documents-")
os.environ["REPORTS_DIR"] = tempfile.mkdtemp(prefix="reports-")

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def fresh_database():
    admin = create_engine(TEST_URL.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_URL.database}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{TEST_URL.database}"'))
    admin.dispose()
    command.upgrade(Config(str(Path(__file__).parent.parent / "alembic.ini")), "head")
    # Concurrent checkpoint indexes must finish before test sessions open transactions.
    from app.graph import open_checkpointer
    with open_checkpointer() as checkpointer:
        checkpointer.setup()
    from app.tools import sync_registry
    sync_registry()  # as the worker does at startup
    yield


@pytest.fixture(autouse=True)
def fake_requirement_agent(monkeypatch):
    """The requirement agent is an LLM call; tests get fixed requirements instead."""
    from app import graph
    from app.schemas import Requirements

    monkeypatch.setattr(graph, "extract_requirements", lambda goal: Requirements(
        category="headphones", budget_inr=None, uses=[], must_haves=["Sony WH-1000XM5"]))


@pytest.fixture
def db():
    from app.db import SessionLocal

    with SessionLocal() as session:
        yield session


# --- the assistant: two signed-up users, a scripted model, and reading a streamed reply ---

@pytest.fixture
def people(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app

    monkeypatch.setenv("AUTH_MODE", "accounts")
    monkeypatch.setenv("AUTH_LOGIN_ATTEMPTS", "1000")
    clients = []
    for _ in range(2):
        client = TestClient(app, client=(f"203.0.113.{uuid.uuid4().int % 250}", 1), headers={"Origin": "http://testserver"})
        assert client.post("/api/v1/auth/signup", json={"email": f"u{uuid.uuid4().hex[:10]}@example.com",
                                                        "password": "correct horse battery"}).status_code == 201
        clients.append(client)
    return clients


@pytest.fixture
def model(monkeypatch):
    """Records what the Chat, Search and Docs agents send and replies with the scripted tokens (an Exception item raises
    there). Structured calls (routing, search queries) answer `route` (default chat) and one query."""
    from app.assistant import chat_agent, document_agent, registry, search_agent
    seen = {"script": ["Hello", ", world"]}

    def stream(messages):
        seen["messages"] = messages
        for item in seen["script"]:
            if isinstance(item, Exception):
                raise item
            yield "groq:test", item
    monkeypatch.setattr(chat_agent, "stream_chain", stream)
    monkeypatch.setattr(search_agent, "stream_chain", stream)
    monkeypatch.setattr(document_agent, "stream_chain", stream)

    def ask(schema, system, human):
        seen.setdefault("asked", []).append(human)
        return schema(agent=seen.get("route", "chat")) if "agent" in schema.model_fields else schema(queries=["q one"])
    monkeypatch.setattr(registry, "ask_llm", ask)
    monkeypatch.setattr(search_agent, "ask_llm", ask)
    return seen


def events(response):
    """A streamed reply's Server-Sent Events as (name, data) pairs."""
    out = []
    for block in response.text.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        out.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return out
