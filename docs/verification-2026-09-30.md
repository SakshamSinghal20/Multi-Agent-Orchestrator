# Local flow verification — 30 September 2026

A fresh run passed through the live HTTP API, polling worker, real Ollama `qwen3.5:4b` planner, both approval gates, and separate HTTP inbox.

Run: `a24832d7-25cf-408c-bd72-f73f9e0d772d`

Database: PostgreSQL 18.6, `orchestrator`, port `5433`, migration `0002`. This is the existing database used by the configured TablePlus connection.

| Record | Verified result |
|---|---|
| `runs` | One new row; final status `COMPLETED`, version 7 |
| `plans` | One plan with model `qwen3.5:4b` |
| `steps` | Two ordered steps, `text.echo` and `inbox.send`; both `COMPLETED` with saved results |
| `decisions` | Plan `confirm` and send `approve` |
| `approvals` | One exact message payload; final status `APPROVED` |
| `outbox` | One stable delivery key; final status `DELIVERED` |
| `inbox_deliveries` | Exactly one matching message; repeated delivery key returned the same row |
| `audit_events` | Nine ordered events covering creation through completion |

At `PLAN_READY`, both steps were persisted as `PENDING`. At `AWAITING_APPROVAL`, the echo result, pending send, approval payload, and outbox row were persisted, and there were zero inbox deliveries. After approval, the send result and final status were persisted. The creation row and creation event were queried immediately after HTTP 201.

Audit order: `RUN_CREATED`, `PLANNING_STARTED`, `PLAN_SAVED`, `PLAN_CONFIRMED`, `STEP_COMPLETED`, `APPROVAL_REQUESTED`, `SEND_APPROVED`, `STEP_COMPLETED`, `RUN_COMPLETED`.

The interrupted verification request `8ccc13a9-a93c-44f0-ab22-f25f7c82fed5` contained identical goal text and retained its distinct run ID and audit history. The worker resumed planning after service restart; its plan was subsequently rejected, with no delivery.

Automated checks: **36 passed** in `orchestrator_test`, including missing model, planner timeout, invalid plan, rejection, stale decisions, lease recovery, lost delivery response, and delivery deduplication. Final `/health` reported database and Ollama `ok`.

Run these queries in TablePlus to inspect the completed run:

```sql
SELECT * FROM runs WHERE id = 'a24832d7-25cf-408c-bd72-f73f9e0d772d';
SELECT * FROM plans WHERE run_id = 'a24832d7-25cf-408c-bd72-f73f9e0d772d';
SELECT * FROM steps WHERE run_id = 'a24832d7-25cf-408c-bd72-f73f9e0d772d' ORDER BY position;
SELECT * FROM decisions WHERE run_id = 'a24832d7-25cf-408c-bd72-f73f9e0d772d' ORDER BY created_at;
SELECT * FROM approvals WHERE run_id = 'a24832d7-25cf-408c-bd72-f73f9e0d772d';
SELECT * FROM outbox WHERE run_id = 'a24832d7-25cf-408c-bd72-f73f9e0d772d';
SELECT * FROM inbox_deliveries WHERE run_id = 'a24832d7-25cf-408c-bd72-f73f9e0d772d';
SELECT * FROM audit_events WHERE run_id = 'a24832d7-25cf-408c-bd72-f73f9e0d772d' ORDER BY sequence;
```

The repeatable live check is `scripts/verify_live_flow.py`.

## Verification after integrating the remote worker

Rebased the local implementation onto upstream commit `fc75577` (worker and LLM planner). The integrated worker uses the upstream LangGraph planning/review structure and PostgreSQL checkpoints, then continues through the two decisions, step execution, and delivery outbox.

Migration `0003` passed both upgrade checks: a copy of the local database retained all 10 existing runs and their records, and an upstream `0002` database with a saved two-step `echo` plan imported both steps as `text.echo`. The development database then upgraded to `0003` without dropping records. A database backup is retained locally in `.impeccable/pre-worker-rebase.pgdump`.

Fresh live run `3cfc2962-db02-4cd3-a517-fadee4103163` completed with two saved results, two decisions, one approved payload, one delivered outbox record, one inbox delivery, and nine audit events. There were zero deliveries before send approval. Repeating the delivery key returned the same row. The graph's PostgreSQL checkpoint resumed after confirmation and had no remaining nodes; `runs.plan` held both steps with `plan_version = 1`.

Final automated check: **43 passed** in `orchestrator_test`. API, worker, inbox, PostgreSQL, and Ollama were restarted and `/health` returned `ok`.
