"""Readiness probes for deployment; no credentials or exception text in responses."""
from datetime import datetime, timedelta, timezone
import sys
import httpx
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from app.db import SessionLocal, WorkerHeartbeat
from app.config import settings

def heartbeat(worker_id):
    with SessionLocal() as db:
        now = datetime.now(timezone.utc)
        db.execute(insert(WorkerHeartbeat).values(id=worker_id, seen_at=now)
                   .on_conflict_do_update(index_elements=['id'], set_={'seen_at':now}))
        db.execute(WorkerHeartbeat.__table__.delete().where(WorkerHeartbeat.seen_at < now - timedelta(days=1)))
        db.commit()

def worker_ready():
    with SessionLocal() as db:
        return db.scalar(select(WorkerHeartbeat.id).where(WorkerHeartbeat.seen_at > datetime.now(timezone.utc) - timedelta(seconds=90)).limit(1)) is not None

def readiness():
    checks = {'database':False, 'worker':False, 'search':False, 'model':False}
    try:
        with SessionLocal() as db:
            db.execute(text('SELECT 1'))
            checks['database'] = True
        checks['worker'] = worker_ready()
    except Exception:
        pass
    try:
        # SearXNG's own liveness URL: a real search here ran every engine on each 30 s health check and got us rate-limited.
        checks['search'] = httpx.get(settings.searxng_url.rstrip('/') + '/healthz', timeout=3).status_code == 200
    except Exception:
        pass
    from app.main import model_available
    checks['model'] = model_available()
    return checks

if __name__ == '__main__':
    try:
        healthy = worker_ready() if '--worker' in sys.argv else all(readiness().values())
    except Exception:
        healthy = False
    sys.exit(0 if healthy else 1)
