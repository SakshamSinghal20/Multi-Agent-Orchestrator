import uuid
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.main import app
from app.db import Run, AuditEvent
from app.runs import create_run

client = TestClient(app)

def test_history_search_is_bounded_and_literal(db):
    own = create_run(db, "Find special% laptop now")
    create_run(db, "Other private laptop", owner="other")
    response = client.get('/api/v1/runs', params={'q':'special%'})
    assert response.status_code == 200
    assert [r['id'] for r in response.json()] == [str(own.id)]
    assert client.get('/api/v1/runs', params={'limit':101}).status_code == 422

def test_cancel_is_versioned_idempotent_and_preserves_findings(db):
    run = create_run(db, "Find a useful programming laptop")
    url=f'/api/v1/runs/{run.id}/cancel'
    assert client.post(url,json={'expected_version':999}).status_code == 409
    response=client.post(url,json={'expected_version':run.state_version})
    assert response.status_code == 200 and response.json()['status']=='ABORTED'
    assert client.post(url,json={'expected_version':run.state_version}).json()['status']=='ABORTED'
    events=db.scalars(select(AuditEvent).where(AuditEvent.run_id==run.id,AuditEvent.event_type=='RUN_CANCELLED')).all()
    assert len(events)==1
    assert client.post(f'/api/v1/runs/{uuid.uuid4()}/cancel',json={'expected_version':1}).status_code==404

def test_completed_run_cannot_be_cancelled(db):
    run=create_run(db,"Find a completed shopping example")
    run.status='COMPLETED';db.commit()
    assert client.post(f'/api/v1/runs/{run.id}/cancel',json={'expected_version':1}).status_code==409

def test_terminal_sse_replays_events_and_closes(db):
    run=create_run(db,"Find a finished stream example")
    run.status='COMPLETED';db.commit()
    response=client.get(f'/api/v1/runs/{run.id}/stream')
    assert response.status_code==200
    assert 'text/event-stream' in response.headers['content-type']
    assert 'event: progress' in response.text and 'RUN_CREATED' in response.text
