import os

# Tests always run against the local compose Postgres unless told otherwise.
os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://orchestrator:local-dev-only@127.0.0.1:5432/orchestrator"
)
