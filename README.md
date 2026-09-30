# Multi-Agent Task Orchestrator

The local workflow is: goal submission → Postgres run → Ollama plan → plan confirmation → safe steps → send approval → local inbox delivery. Each accepted goal creates its own `runs` row and `RUN_CREATED` audit event before the API returns 201. Plans, steps, decisions, approvals, and delivery attempts also live in Postgres and can be inspected in TablePlus.

The first tool registry contains `text.echo` and `inbox.send`. A plan may contain one inbox send, and that send must be the final step. The worker pauses before it until you approve its exact message.

## Windows setup on this machine

The current PostgreSQL 18.6 instance serves `orchestrator` on `127.0.0.1:5433`; TablePlus is already connected to it. Keep `DATABASE_URL` in `.env` pointed at this same database. `compose.yaml` remains an optional way to start a separate Postgres instance on another machine.

Use Python 3.12 or newer. Python 3.14 is installed on this machine:

```powershell
py -3.14 -m venv .venv-local
.\.venv-local\Scripts\python.exe -m pip install -e '.[test]'
.\.venv-local\Scripts\python.exe -m alembic upgrade head
ollama pull qwen3.5:4b
```

The migration adds tables without dropping existing runs. To use another Ollama model or local endpoint, set `OLLAMA_MODEL` or `OLLAMA_BASE_URL` in `.env` and pull that model first.

Start three processes in separate terminals:

```powershell
.\.venv-local\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
.\.venv-local\Scripts\python.exe -m uvicorn app.inbox:app --port 8001
.\.venv-local\Scripts\python.exe -m app.worker
```

Open <http://127.0.0.1:8000>. A sample goal is: “Echo hello, then send hello to the local inbox.” The page shows the plan and requires confirmation. It then shows the inbox message and asks for a separate send approval. `/health` returns 503 until both Postgres and the configured Ollama model are ready.

## API and stored records

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/runs` | Create one run for each accepted goal. |
| `GET /api/v1/runs/{id}` | Read run status and version. |
| `GET /api/v1/runs/{id}/events` | Read append-only audit events; supports `after_sequence`. |
| `GET /api/v1/runs/{id}/plan` | Read the plan, steps, arguments, and results. |
| `POST /api/v1/runs/{id}/decision` | Confirm or reject the plan with `{"decision":"confirm","expected_version":3}`. |
| `GET /api/v1/runs/{id}/approvals` | Read pending and decided send approvals. |
| `POST /api/v1/runs/{id}/approvals/{approval_id}/decision` | Approve or reject the send with its current `expected_version`. |
| `GET /health` | Check database connectivity and Ollama model availability. |

The approval decision uses `approve` or `reject`. Fetch the current run to obtain its version before submitting either decision. Stale or repeated decisions return 409. Invalid goal submissions return 422 and do not create a run. Other GET requests and page polling are not stored as request records.

TablePlus shows the workflow in `runs`, `audit_events`, `tool_registry`, `plans`, `steps`, `decisions`, `approvals`, `outbox`, and `inbox_deliveries`. The inbox runs as a separate HTTP service; its demonstration delivery table uses the same local Postgres database for easy inspection. It deduplicates repeated requests by `delivery_key`. A future external provider must honor a comparable key for the same send-once behavior.

Planning uses the LangGraph in `app/graph.py`, with PostgreSQL checkpoints and an operator review pause. The worker resumes that graph after plan confirmation, then dispatches the persisted steps through the approval and outbox flow. `runs.plan` and `plan_version` expose the saved plan alongside the normalized `plans` and `steps` tables. `lease_until` is the worker lease deadline; `lease_expires_at` remains a Python compatibility alias. The planner reads the templates in `prompts/` and calls the configured local Ollama endpoint with a JSON schema and a 300-second timeout.

Migration `0003` reconciles the two historical `0002` layouts without deleting saved records. It also imports plans saved by the earlier planning-only worker into `plans` and `steps`, accepting its `echo` tool as `text.echo`.

## Tests

```powershell
.\.venv-local\Scripts\python.exe -m pytest -q
```

Tests drop and recreate only `orchestrator_test`; they never drop the development `orchestrator` database. The test database URL must end in `_test`.

To verify the running local services and inspect persistence at each approval gate:

```powershell
.\.venv-local\Scripts\python.exe scripts\verify_live_flow.py
```

This creates a real run in `orchestrator`, calls Ollama, confirms the plan, approves a demonstration inbox message, checks every saved record, and retries its delivery key to verify deduplication. Start the API, worker, inbox, Postgres on port 5433, and Ollama first.
