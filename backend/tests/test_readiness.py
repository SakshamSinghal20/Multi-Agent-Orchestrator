from datetime import datetime, timedelta, timezone
from app.db import WorkerHeartbeat
from app.readiness import heartbeat, worker_ready, readiness

def test_worker_probe_requires_recent_heartbeat(db):
    db.query(WorkerHeartbeat).delete(); db.commit()
    assert not worker_ready()
    heartbeat('test-worker')
    assert worker_ready()
    row = db.get(WorkerHeartbeat, 'test-worker')
    row.seen_at = datetime.now(timezone.utc) - timedelta(seconds=100)
    db.commit()
    assert not worker_ready()

def test_readiness_reports_dependency_failure_without_raw_details(db, monkeypatch):
    from app import readiness as module, main
    monkeypatch.setattr(main, 'model_available', lambda: False)
    def failed(*a, **k): raise RuntimeError('secret host connection detail')
    monkeypatch.setattr(module.httpx, 'get', failed)
    checks = readiness()
    assert checks['database'] and not checks['search'] and not checks['model']
    assert 'secret' not in str(checks)

def test_search_probe_checks_searxng_is_up_without_searching(db, monkeypatch):
    from app import readiness as module, main
    monkeypatch.setattr(main, 'model_available', lambda: True)
    urls = []
    monkeypatch.setattr(module.httpx, 'get', lambda url, **k: urls.append(url) or type('R', (), {'status_code': 200})())
    assert readiness()['search']
    assert len(urls) == 1 and urls[0].endswith('/healthz')
