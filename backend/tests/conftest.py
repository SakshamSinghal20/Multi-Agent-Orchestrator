import os
import tempfile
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
