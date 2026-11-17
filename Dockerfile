# The React app is built in its own stage; only its static output reaches the runtime image.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/index.html web/tsconfig.json web/vite.config.ts ./
COPY web/src ./src
RUN npm run build

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app/backend
COPY backend/pyproject.toml ./pyproject.toml
COPY backend/app ./app
# libatomic1: Playwright's bundled Node needs it from 1.65 on, and the slim image doesn't have it.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && python -m pip install --no-cache-dir . \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 orchestrator

COPY backend/prompts ./prompts
COPY backend/migrations ./migrations
COPY backend/alembic.ini ./alembic.ini
COPY frontend /app/frontend
COPY --from=web /web/dist /app/web/dist
# The Code agent's workspaces; compose.app.yaml mounts a volume here so they survive rebuilds.
RUN mkdir -p /app/data/workspaces && chown -R orchestrator /app/data

USER orchestrator
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
