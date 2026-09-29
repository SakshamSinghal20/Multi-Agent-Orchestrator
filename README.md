# Multi-Agent Task Orchestrator

The common pipeline every run goes through, independent of use case:

goal (browser) → API → Postgres → worker → LLM plan → operator confirms → worker dispatches steps to tools.

Built in slices; see the commit history. Local and free only: Postgres in Docker, LLM via Ollama (from slice 3).

## Setup (macOS / Linux)

```bash
cp .env.example .env            # app, alembic and uvicorn all read it automatically
docker compose up -d postgres
uv venv && uv pip install --python .venv/bin/python -e '.[test]'
source .venv/bin/activate
alembic upgrade head            # creates/updates the tables
```

## Run

```bash
uvicorn app.main:app --reload
curl http://127.0.0.1:8000/health
```

## Test

Needs the compose Postgres running. Tests drop and rebuild their own `orchestrator_test` database from the migrations; the dev database is never touched.

```bash
pytest
```

## Data model

- `runs`: the current state of each run. `status` only changes through `app.runs.transition()`, which checks the move against `TRANSITIONS` in `app/schemas.py` and the caller's `expected_version`, then bumps `state_version` and writes an audit event in the same transaction.
- `audit_events`: the append-only history. A database trigger refuses UPDATE, DELETE and TRUNCATE.

Schema changes go through a new Alembic migration in `migrations/versions/`.
