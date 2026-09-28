# Multi-Agent Task Orchestrator

The common pipeline every run goes through, independent of use case:

goal (browser) → API → Postgres → worker → LLM plan → operator confirms → worker dispatches steps to tools.

Built in slices; see the commit history. Local and free only: Postgres in Docker, LLM via Ollama (from slice 3).

## Setup (macOS / Linux)

```bash
cp .env.example .env
docker compose up -d postgres
uv venv && source .venv/bin/activate
uv pip install -e '.[test]'
```

## Run

```bash
uvicorn app.main:app --env-file .env --reload
curl http://127.0.0.1:8000/health
```

## Test

Needs the compose Postgres running.

```bash
pytest
```
