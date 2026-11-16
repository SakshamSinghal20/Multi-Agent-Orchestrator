import uuid
from datetime import datetime, timezone, timedelta

from fastapi.testclient import TestClient
from app.main import app
from app.db import Run, Plan, Step
from app.evidence import capture_evidence

client = TestClient(app)


def saved_run(db, evidence=True):
    run = Run(owner='local', goal='Find headphones for travel', status='COMPLETED', state_version=7, plan_version=1)
    db.add(run)
    db.flush()
    plan = Plan(run_id=run.id, version=1, summary='Saved research', model='test', requirements={
        'category':'headphones', 'budget_inr':5000, 'uses':[], 'must_haves':[]})
    db.add(plan)
    db.flush()
    e = capture_evidence('sony', '30 hours', 'https://example.com/sony', 'Battery lasts 30 hours.', 'Battery lasts 30 hours.', datetime.now(timezone.utc)).model_dump(mode='json')
    result = {'products':[{'name':'Sony XM5', 'product_id':'sony', 'specs':[{'criterion':'Battery', 'value':'30 hours', 'status':'supported', 'evidence':[e] if evidence else []}]}]}
    db.add(Step(plan_id=plan.id, run_id=run.id, position=1, step_key='specs', summary='Specs', tool='agent.specs', arguments={}, status='COMPLETED', result=result))
    db.commit()
    return run


def send(run, content='Compare the saved options', key=None, version=7):
    return client.post(f'/api/v1/runs/{run.id}/messages', json={'content':content, 'client_message_id':str(key or uuid.uuid4()), 'expected_version':version})


def test_grounded_chat_and_durable_history(db, monkeypatch):
    run = saved_run(db)
    from app import conversation
    def select_reply(schema, system, human):
        import json
        context = json.loads(human)
        return conversation.FoundReply(product_ids=['sony'], evidence_ids=[context['saved']['evidence'][0]['id']])
    monkeypatch.setattr(conversation, 'ask_llm', select_reply)
    response = send(run)
    assert response.status_code == 200, response.text
    turn = response.json()
    assert turn['status'] == 'COMPLETED'
    assert '30 hours' in turn['answer']
    assert 'Sony XM5' in turn['answer']
    assert turn['citations'][0]['product_id'] == 'sony'
    assert turn['plan_version'] == 1
    assert client.get(f'/api/v1/runs/{run.id}/messages').json()['turns'] == [turn]


def test_idempotent_client_id_and_stale_version(db, monkeypatch):
    run = saved_run(db)
    from app import conversation
    monkeypatch.setattr(conversation, 'ask_llm', lambda *a: conversation.FoundReply())
    key = uuid.uuid4()
    first = send(run, key=key).json()
    assert send(run, key=key).json()['id'] == first['id']
    assert send(run, content='Different question', key=key).status_code == 409
    assert send(run, version=6).status_code == 409


def test_unknown_evidence_and_model_failure(db, monkeypatch):
    run = saved_run(db, evidence=False)
    from app import conversation
    monkeypatch.setattr(conversation, 'ask_llm', lambda *a: conversation.FoundReply())
    turn = send(run).json()
    assert 'unknown' in turn['answer'].lower()
    assert turn['citations'] == []
    def fail(*args):
        raise RuntimeError('provider private detail')
    monkeypatch.setattr(conversation, 'ask_llm', fail)
    failed = send(run).json()
    assert failed['status'] == 'FAILED'
    assert failed['citations'] == []
    assert 'provider private detail' not in failed['answer']


def test_foreign_product_and_claim_mismatch_are_not_cited():
    from app.conversation import saved_context
    e = capture_evidence('other', '30 hours', 'https://example.com/a', 'Battery lasts 30 hours.', 'Battery lasts 30 hours.', datetime.now(timezone.utc)).model_dump(mode='json')
    products, evidence, _ = saved_context([{'products':[{'name':'Sony XM5', 'product_id':'sony', 'specs':[
        {'value':'30 hours', 'status':'supported', 'evidence':[e]}]}]}])
    assert products == {'sony':'Sony XM5'}
    assert evidence == {}
    e['product_id'] = 'sony'
    _, evidence, _ = saved_context([{'products':[{'name':'Sony XM5', 'product_id':'sony', 'specs':[
        {'value':'99 hours', 'status':'supported', 'evidence':[e]}]}]}])
    assert evidence == {}


def test_model_cannot_invent_numeric_budget(db, monkeypatch):
    run = saved_run(db)
    from app import conversation
    monkeypatch.setattr(conversation, 'ask_llm', lambda *a: conversation.FoundReply(
        action='revise', patch=conversation.RequirementPatch(budget_inr=9000)))
    turn = send(run, content='Make it cheaper').json()
    assert turn['status'] == 'FAILED'
    assert turn['revision_id'] is None


def test_processing_reservation_is_committed_before_model_call(db, monkeypatch):
    run = saved_run(db)
    from app import conversation
    def select_reply(*args):
        history = client.get(f'/api/v1/runs/{run.id}/messages').json()['turns']
        assert history[0]['status'] == 'PROCESSING'
        return conversation.FoundReply()
    monkeypatch.setattr(conversation, 'ask_llm', select_reply)
    assert send(run).json()['status'] == 'COMPLETED'


def test_invalid_or_empty_selected_evidence_means_unknown(db, monkeypatch):
    run = saved_run(db)
    from app import conversation
    for selected in ([], ['invented']):
        monkeypatch.setattr(conversation, 'ask_llm', lambda *a: conversation.FoundReply(evidence_ids=selected))
        turn = send(run, content='What is its waterproof rating?').json()
        assert 'unknown' in turn['answer'].lower()
        assert '30 hours' not in turn['answer']
        assert turn['citations'] == []


def test_selected_other_product_evidence_does_not_answer_for_sony():
    from app.conversation import FoundReply, render_reply
    record = {'id':'other-evidence', 'product_id':'other', 'evidence_quote':'Waterproof IP67', 'claim':'IP67'}
    answer, citations = render_reply(FoundReply(product_ids=['sony'], evidence_ids=['other-evidence']),
                                    {'sony':'Sony XM5', 'other':'Other model'}, {'other-evidence':record}, {})
    assert 'Unknown' in answer
    assert 'IP67' not in answer
    assert citations == []


def test_only_completed_steps_are_available_to_chat(db, monkeypatch):
    run = saved_run(db)
    from sqlalchemy import select
    step = db.scalar(select(Step).where(Step.run_id == run.id))
    step.status = 'RUNNING'
    run.status = 'EXECUTING'
    db.commit()
    from app import conversation
    monkeypatch.setattr(conversation, 'ask_llm', lambda *a: conversation.FoundReply())
    turn = send(run).json()
    assert 'in progress' in turn['answer']
    assert 'unknown' in turn['answer'].lower()
    assert turn['citations'] == []


def test_unknown_run_and_invalid_message():
    assert client.get(f'/api/v1/runs/{uuid.uuid4()}/messages').status_code == 404
    response = client.post(f'/api/v1/runs/{uuid.uuid4()}/messages', json={
        'content':' ', 'expected_version':1, 'client_message_id':str(uuid.uuid4())})
    assert response.status_code == 422


def test_explicit_budget_change_proposes_revision_without_starting_run(db, monkeypatch):
    from app import conversation
    from app.db import RequirementRevision
    from sqlalchemy import select, func
    run = saved_run(db)
    before = db.scalar(select(func.count()).select_from(Run))
    monkeypatch.setattr(conversation, 'ask_llm', lambda *a: conversation.FoundReply(
        action='revise', patch=conversation.RequirementPatch(budget_inr=80000)))
    turn = send(run, content='Raise my budget to 80000').json()
    assert turn['status'] == 'COMPLETED', turn
    revision = db.get(RequirementRevision, uuid.UUID(turn['revision_id']))
    assert revision.status == 'PROPOSED'
    assert revision.requirements['budget_inr'] == 80000
    assert revision.child_run_id is None
    assert db.scalar(select(func.count()).select_from(Run)) == before


def test_selector_receives_bounded_completed_history_without_source_bodies(db, monkeypatch):
    import json
    from app import conversation
    from app.db import ChatTurn
    run = saved_run(db)
    for number in range(8):
        db.add(ChatTurn(run_id=run.id, client_message_id=uuid.uuid4(), question=f'Prior question {number}',
                       answer='Saved answer with private source body', status='COMPLETED', plan_version=1,
                       created_at=datetime.now(timezone.utc) - timedelta(minutes=10-number),
                       citations=[{'id':f'evidence-{number}', 'product_id':'sony', 'claim':'30 hours',
                                   'source_text':'PRIVATE SOURCE BODY'}]))
    db.add(ChatTurn(run_id=run.id, client_message_id=uuid.uuid4(), question='Failed question',
                   answer='', status='FAILED', citations=[], plan_version=1))
    db.commit()
    def select_reply(schema, system, human):
        history = json.loads(human)['saved']['history']
        assert len(history) == 6
        assert history[-1]['question'] == 'Prior question 7'
        assert history[0]['question'] == 'Prior question 2'
        assert history[-1]['citations'][0]['product_id'] == 'sony'
        assert 'PRIVATE SOURCE BODY' not in human
        assert 'private source body' not in human
        return conversation.FoundReply()
    monkeypatch.setattr(conversation, 'ask_llm', select_reply)
    assert send(run, content='What about its battery?').json()['status'] == 'COMPLETED'
