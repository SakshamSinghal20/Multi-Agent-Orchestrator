# Multi-Agent Task Orchestrator

A working slice of the sequence in the supplied diagram: browser → API → database → worker → provider. The operator creates a run, reviews a generated plan, watches registered steps execute, approves an exact email payload, and sees the delivery receipt and audit timeline.

The default provider is a local demo. It uses clearly marked fictional pricing sources and writes approved messages to a database outbox. No email leaves the machine in demo mode.

The planner in this slice is deterministic and accepts pricing research goals. A model-backed planner is outside this first implementation; the same plan schema and tool registry validate its future output.

## Run locally

Python 3.11 or newer is required.

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -e '.[test]'
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The API documentation is at `/docs`. The local database is `orchestrator.db` and is ignored by Git.

To test the complete workflow:

1. Enter a report recipient and create a run. Leave the source fields blank for fictional sample data.
2. Review the generated three-step plan and choose **Confirm and start**.
3. Wait for the research and report steps to finish. Preview or download the report.
4. Review the email payload and choose **Approve and send**, or reject it.
5. Inspect the receipt. Expand Report or Activity history for details. In demo mode, the approved message stays in the database outbox.

## Run with PostgreSQL

The supplied `compose.yaml` starts PostgreSQL, the API, and a separate worker:

```powershell
docker compose up --build
```

The browser is available at `http://127.0.0.1:8000`. Docker is optional for the local SQLite mode. The compose file uses a local development password and binds the API to localhost.

## Optional live source pages

Set `ALLOWED_SOURCE_DOMAINS` to three comma-separated hostnames and enter HTTPS pricing URLs from those hosts in the form. The research adapter retrieves bounded HTML pages and records visible text and price strings. It does not infer plan equivalence or verify billing terms. Redirects and private IP ranges are blocked.

## Optional SMTP delivery

Set `DELIVERY_MODE=smtp`, `ALLOWED_RECIPIENTS`, and the `SMTP_*` settings in `.env.example`. The worker requires the exact approval before any SMTP call. A started SMTP attempt is never retried blindly: if a provider timeout leaves the outcome unknown, the run ends in `DELIVERY_UNCERTAIN` for manual review.

This first slice has no login or tenant separation. Keep it on a trusted local machine. It does not yet include LangGraph, sandboxed code, vector memory, critique/replanning, or offline replay from the wider project documents.

## Verify

```powershell
& .\.venv\Scripts\python.exe -m pytest -q
```
