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
```

Open http://127.0.0.1:8000, type a goal and submit. The page shows the run and its activity. API docs are at `/docs`.

| Endpoint | Does |
|---|---|
| `POST /api/v1/runs` `{"goal": "..."}` | Creates a run (goal: 10–2000 chars) → 201, status `CREATED` |
| `GET /api/v1/runs/{id}` | Current state of a run |
| `GET /api/v1/runs/{id}/events?after_sequence=N` | The run's audit events after sequence N |
| `GET /health` | Checks the database connection |

Errors always look like `{"error": {"code", "message", "request_id", "details"}}`, and every response has an `X-Request-ID` header.

## Test

Needs the compose Postgres running. Tests drop and rebuild their own `orchestrator_test` database from the migrations; the dev database is never touched.

```bash
pytest
```

## Data model

- `runs`: the current state of each run. `status` only changes through `app.runs.transition()`, which checks the move against `TRANSITIONS` in `app/schemas.py` and the caller's `expected_version`, then bumps `state_version` and writes an audit event in the same transaction.
- `audit_events`: the append-only history. A database trigger refuses UPDATE, DELETE and TRUNCATE.

Schema changes go through a new Alembic migration in `migrations/versions/`.

To browse the data (TablePlus, psql, etc.): host `127.0.0.1`, port **5433** (not 5432, so it doesn't clash with a locally installed Postgres), user `orchestrator`, password `local-dev-only`, database `orchestrator`.
