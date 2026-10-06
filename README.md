# Multi-Agent Task Orchestrator

The pipeline every run goes through, independent of use case:

goal (browser) → API → Postgres → worker → LLM plan → **operator confirms the plan** → worker runs the steps with their tools, pausing **for operator approval** before any tool that needs it → COMPLETED.

Local and free only: Postgres, and an LLM through Ollama (any LangChain `provider:model` works).

**Use case: price hunt.** "Find the cheapest Sony WH-1000XM5 in India and email me the best 3 offers." The worker searches Amazon, Flipkart, Reliance Digital and Vijay Sales, keeps only offers for that exact product, ranks them, and emails you the list after you approve it.

## How it works

- **Tools** are defined once, in `app/tools.py`: name, description, argument and result models, the function that runs, `requires_approval`, and `input_from` (the tool whose result it reads; the worker passes that step's result in). The worker copies them into the `tool_registry` table at startup; that table's `active` column switches a tool on or off without a deploy. Today's tools:
  - `stores.search`: each store's own search page (`app/stores.py`). Plain HTTP first; headless Chromium (Playwright) for stores that render results with JavaScript (Vijay Sales) or when HTTP is blocked. A store that fails is listed in `failed` and doesn't stop the others. Croma blocks headless Chromium too, so it's left out.
  - `offers.compare`: keeps offers whose name contains every word of the product, drops accessories (under half the median price) and duplicate links, ranks cheapest first, flags `max_price`. No LLM.
  - `notify.email`: emails the ranked list over SMTP (needs approval). One email per step, however often it's retried.
- **Planning** (`app/graph.py`): the worker sends `prompts/planner_pre.md` (with the active tools) + the goal + `prompts/planner_post.md` to `LLM_MODEL` via LangChain structured output, then validates the plan: known tools, arguments match, `depends_on` only names earlier steps, a tool with `input_from` depends on a step of that tool, and an approval tool only as the final step. An unsupported goal comes back as an empty plan whose summary says why.
- **The flow is one LangGraph** with Postgres checkpoints: `planner` → `plan_review` (pause) → `dispatch`, one step at a time. The run pauses at PLAN_READY for you to confirm, and at AWAITING_APPROVAL before a tool that needs approval. Your decision changes `runs.status`; the worker then resumes the graph.
- **Tool calls** get the step id as an idempotency key, so a retry after a crash or a lost reply never repeats a side effect. A failing call is retried up to 3 times, then the run is EXECUTION_FAILED.

## Setup

Needs Python 3.12+, [Ollama](https://ollama.com), and Postgres 16+ on `127.0.0.1:5433`. The easiest way to get that Postgres is Docker: `docker compose up -d postgres`. A locally installed Postgres works too; point `DATABASE_URL` at it.

**macOS / Linux**

```bash
cp .env.example .env            # app, alembic and the worker all read it
docker compose up -d postgres mailpit
uv venv && uv pip install --python .venv/bin/python -e '.[test]'
source .venv/bin/activate
playwright install chromium     # headless browser for stores that need one (~100 MB)
alembic upgrade head
ollama pull qwen3.5:9b          # or set LLM_MODEL in .env and pull that model
```

**Windows (PowerShell)**

```powershell
copy .env.example .env
docker compose up -d postgres mailpit   # or use a local Postgres on port 5433
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[test]'
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m alembic upgrade head
ollama pull qwen3.5:9b
```

## Run

Three terminals (on Windows use `.\.venv\Scripts\python.exe -m ...`):

```bash
ollama serve                         # skip if the Ollama app is already running
uvicorn app.main:app --reload        # API + page on http://127.0.0.1:8000
python -m app.worker                 # plans runs and runs their steps
```

Open http://127.0.0.1:8000 and try: "Find the cheapest Sony WH-1000XM5 in India and email me the best 3 offers." The page shows the plan (search → compare → email) with Confirm / Reject. After you confirm, the search and compare steps run (about 15 s), and the page asks you to approve the email, showing the ranked offers it will send. Approve, then open Mailpit at http://127.0.0.1:8025 to read it. To send real email instead, set the `SMTP_*` and `NOTIFY_EMAIL` values in `.env` (see `.env.example`). `/health` returns 503 until both Postgres and the Ollama model are available.

## API

| Endpoint | Does |
|---|---|
| `POST /api/v1/runs` `{"goal": "..."}` | Creates a run (goal: 10–2000 chars) → 201, status `CREATED` |
| `GET /api/v1/runs/{id}` | Current state and `state_version` of a run |
| `GET /api/v1/runs/{id}/events?after_sequence=N` | The run's audit events after sequence N |
| `GET /api/v1/runs/{id}/plan` | The current plan version with its steps, statuses and results |
| `POST /api/v1/runs/{id}/decision` `{"decision", "expected_version"}` | `confirm`/`reject` at PLAN_READY, `approve`/`reject` at AWAITING_APPROVAL |
| `GET /health` | Checks the database and the Ollama model |

A decision must carry the run's current `state_version`. A stale version, or a decision that doesn't match the pause, returns 409. Errors always look like `{"error": {"code", "message", "request_id", "details"}}`, and every response has an `X-Request-ID` header.

## Data model

- `runs`: the current state of each run. `status` only changes through `app.runs.transition()`, which checks the move against `TRANSITIONS` in `app/schemas.py` and the caller's `expected_version`, then bumps `state_version` and writes an audit event in the same transaction. `plan_version` points at the current plan; `lease_owner` / `lease_until` show which worker holds the run.
- `audit_events`: the append-only history, including every decision (`PLAN_CONFIRMED`, `STEP_APPROVED`, ...) and the full plan JSON in `PLAN_SAVED`. A database trigger refuses UPDATE, DELETE and TRUNCATE.
- `plans`: one row per (run, version), with the summary and the model that wrote it. `steps`: each plan's steps (`step_key`, `depends_on`, tool, arguments) and their execution state (status, result, error, attempts).
- `tool_registry`: the tools from `app/tools.py`, plus the `active` switch.
- `notifications`: each email `notify.email` sent, unique per step; `sent_at` is set once the SMTP server accepted it.
- LangGraph's checkpoint tables record where each run's graph paused; the worker creates them at startup.

Schema changes go through a new Alembic migration in `migrations/versions/`. To browse the data (TablePlus, psql, ...): host `127.0.0.1`, port **5433**, user `orchestrator`, password `local-dev-only`, database `orchestrator`.

## Test

Needs Postgres running. Tests drop and rebuild their own `orchestrator_test` database from the migrations; the dev database is never touched. The LLM, the stores and SMTP are faked, so neither Ollama nor the network is needed: the stores answer with real search pages saved in `tests/fixtures/`. When a store changes its markup and its parser breaks, save a fresh page there and fix the parser in `app/stores.py`.

```bash
pytest
```
