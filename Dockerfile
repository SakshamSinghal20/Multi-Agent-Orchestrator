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
COPY research/index.html /app/research/index.html
COPY --from=web /web/dist /app/web/dist
# The Docs agent's embedding model, downloaded at build time so containers never fetch it.
ENV EMBEDDING_CACHE_DIR=/app/data/models
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/app/data/models')"
# The Code agent's workspaces and the Docs agent's PDFs; compose.app.yaml mounts volumes here so they survive rebuilds.
RUN mkdir -p /app/data/workspaces /app/data/documents && chown -R orchestrator /app/data

USER orchestrator
EXPOSE 8000
# Trust X-Forwarded-* from any peer: only the proxy can reach 8000 (compose binds it to 127.0.0.1 and the docker network).
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
