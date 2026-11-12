import json
from pathlib import Path

import httpx

from app import evaluate


def test_checks_every_choice_against_independent_labels():
    case = {'id': 'x', 'expected_budget_inr': 100, 'expected_models': ['Exact Model'], 'expected_outcome': 'recommendation'}
    plan = {'requirements': {'budget_inr': 200, 'requested_models': []}, 'steps': [{'tool': 'agent.decision', 'result': {'pick': {'name': 'Exact Model', 'price_inr': 99}, 'runners_up': [{'name': 'Other', 'price_inr': 150}]}}]}
    report = evaluate.assess(case, {'status': 'COMPLETED'}, plan)
    assert report['recommendation_count'] == 2
    assert report['constraint_pass'] is False
    assert len(report['violations']) >= 3


def test_resume_no_duplicate_and_never_approve_email(tmp_path):
    calls = []
    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path.endswith('/plan'):
            return httpx.Response(200, json={'requirements': {}, 'steps': [{'tool': 'notify.email'}]})
        if request.url.path.endswith('/events'):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={'id': 'saved', 'status': 'AWAITING_APPROVAL', 'state_version': 4})
    case = {'id': 'x', 'goal': 'Find headphones. Do not email.', 'expected_outcome': 'recommendation'}
    (tmp_path / 'x.json').write_text(json.dumps({'run_id': 'saved', 'attempts': []}))
    with httpx.Client(transport=httpx.MockTransport(handler), base_url='http://test') as client:
        result = evaluate.run_case(client, case, tmp_path, timeout=0.01, interval=0)
    assert not any(method == 'POST' for method, path in calls)
    assert result['run_id'] == 'saved'
    assert result['outcome'] == 'blocked_approval'
    assert len(result['attempts']) == 1


def test_conflict_refetch_and_immediate_id_persistence(tmp_path):
    count = 0
    def handler(request):
        nonlocal count
        if request.method == 'POST' and request.url.path.endswith('/runs'):
            return httpx.Response(201, json={'id': 'new'})
        assert json.loads((tmp_path / 'x.json').read_text())['run_id'] == 'new'
        if request.url.path.endswith('/decision'):
            return httpx.Response(409)
        if request.url.path.endswith('/plan'):
            return httpx.Response(200, json={'requirements': {}, 'steps': []})
        if request.url.path.endswith('/events'):
            return httpx.Response(200, json=[])
        count += 1
        return httpx.Response(200, json={'status': 'PLAN_READY' if count == 1 else 'REJECTED', 'state_version': count})
    with httpx.Client(transport=httpx.MockTransport(handler), base_url='http://test') as client:
        result = evaluate.run_case(client, {'id':'x','goal':'Find headphones. Do not email.', 'expected_outcome':'rejected'}, tmp_path, timeout=1, interval=0)
    assert result['outcome'] == 'expected_rejection'


def test_zero_denominators_and_manual_judgments(tmp_path):
    assert evaluate.summarize([])['constraint_pass_rate'] is None
    evaluate.export_reports([], tmp_path, seed=42)
    assert (tmp_path / 'manual_claims.csv').exists()
    assert evaluate.read_manual(tmp_path / 'manual_claims.csv')['accuracy'] is None


def test_goal_pack_is_labeled_and_no_email():
    cases = json.loads((Path(evaluate.__file__).parents[1] / 'evals/goals.json').read_text())
    assert len(cases) == 18
    assert all('do not email' in c['goal'].lower() for c in cases)
    assert {c['category'] for c in cases} == {'laptop','phone','headphone','mixer','shoes'}

def test_completed_without_recommendation_is_not_success(tmp_path):
    def handler(request):
        if request.url.path.endswith('/plan'):
            return httpx.Response(200, json={'requirements': {'budget_inr': 1}, 'steps': []})
        if request.url.path.endswith('/events'):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={'id':'r', 'status':'COMPLETED'})
    with httpx.Client(transport=httpx.MockTransport(handler),base_url='http://test') as client:
        result = evaluate.run_case(client, {'id':'x','goal':'Find laptop. Do not email.','expected_outcome':'recommendation'},tmp_path)
    assert result['outcome'] == 'missing_recommendation'


def test_manual_samples_preserve_judgments_and_measure_quotes(tmp_path):
    evidence = {'id':'e','claim':'battery lasts 8h','source_url':'https://example.com','evidence_quote':'8h','source_text':'lasts 8h'}
    result = {'case':{'id':'x'},'run_id':'r','plan':{'evidence':[evidence]},'outcome':'completed'}
    summary = evaluate.export_reports([result], tmp_path)
    assert summary['mechanical_quote_coverage'] == 1
    path = tmp_path / 'manual_claims.csv'
    original = path.read_text()
    path.write_text(original.replace('lasts 8h,,','lasts 8h,supported,'))
    evaluate.export_reports([result], tmp_path)
    assert evaluate.read_manual(path)['accuracy'] == 1

def test_assessment_ignores_other_tools_and_rejects_nonfinite_prices():
    case = {'expected_budget_inr':100,'expected_models':['WH-1000XM5']}
    plan = {'requirements':{'budget_inr':100,'requested_models':['WH1000 XM5']},'steps':[
        {'tool':'other','result':{'pick':{'name':'wrong','price_inr':1}}},
        {'tool':'agent.decision','result':{'pick':{'name':'WH1000XM5','price_inr':float('nan')},'runners_up':[{'name':'WH1000XM5','price_inr':-1}]}}]}
    report = evaluate.assess(case,{'status':'COMPLETED'},plan)
    assert report['recommendation_count'] == 2
    assert len(report['violations']) == 2


def test_infrastructure_failure_not_expected_abstention(tmp_path):
    def handler(request):
        if request.url.path.endswith('/plan'): return httpx.Response(200,json={'steps':[]})
        if request.url.path.endswith('/events'): return httpx.Response(200,json=[])
        return httpx.Response(200,json={'id':'r','status':'EXECUTION_FAILED','error':'SMTP offline'})
    case = {'id':'x','goal':'Find laptop. Do not email.','expected_outcome':'no_recommendation','expected_failure_pattern':'within.*budget'}
    with httpx.Client(transport=httpx.MockTransport(handler),base_url='http://test') as client:
        result = evaluate.run_case(client,case,tmp_path)
    assert result['outcome'] == 'unexpected_failure'


def test_claim_coverage_binds_spec_and_review_claims():
    ev = {'id':'e','product_id':'p','claim':'2 kg','source_url':'https://example.com','evidence_quote':'2 kg','source_text':'Weight 2 kg','retrieved_at':'2026-11-12T00:00:00Z','source_kind':'page'}
    result = {'plan':{'steps':[{'tool':'agent.specs','result':{'products':[{'product_id':'p','specs':[{'criterion':'Weight','value':'2 kg','status':'supported','evidence':[ev]},{'criterion':'RAM','value':'unknown','status':'unknown'}]}]}},{'tool':'agent.review','result':{'products':[{'product_id':'p','pros':[{'point':'Great battery','evidence':ev}],'cons':[]}]}}]}}
    assert evaluate.claim_coverage(result) == (1,2)


def test_timeout_clears_prior_assessment_and_preserves_id(tmp_path):
    (tmp_path/'x.json').write_text(json.dumps({'run_id':'r','attempts':[],'assessment':{'workflow_completed':True}}))
    def handler(request):
        if request.url.path.endswith('/plan'): return httpx.Response(404)
        if request.url.path.endswith('/events'): return httpx.Response(200,json=[])
        return httpx.Response(200,json={'status':'PLANNING'})
    with httpx.Client(transport=httpx.MockTransport(handler),base_url='http://test') as client:
        result = evaluate.run_case(client,{'id':'x','goal':'Find laptop. Do not email.'},tmp_path,timeout=.001,interval=.002)
    assert result['outcome']=='timeout'
    assert 'assessment' not in result


def test_reject_payload_and_block_email_plan(tmp_path):
    payloads=[]
    def handler(request):
        if request.url.path.endswith('/decision'):
            payloads.append(json.loads(request.content))
            return httpx.Response(200,json={})
        if request.url.path.endswith('/plan'): return httpx.Response(200,json={'steps':[]})
        if request.url.path.endswith('/events'): return httpx.Response(200,json=[])
        return httpx.Response(200,json={'id':'r','status':'REJECTED' if payloads else 'PLAN_READY','state_version':9})
    with httpx.Client(transport=httpx.MockTransport(handler),base_url='http://test') as client:
        evaluate.run_case(client,{'id':'x','goal':'Find laptop. Do not email.','expected_outcome':'rejected'},tmp_path,interval=0)
    assert payloads==[{'decision':'reject','expected_version':9}]


def test_validate_cases_rejects_unsafe_and_duplicate_ids():
    import pytest
    for cases in [[{'id':'../x'}],[{'id':'x'},{'id':'x'}]]:
        with pytest.raises(ValueError): evaluate.validate_cases(cases)

def test_email_plan_blocked_before_confirmation(tmp_path):
    def handler(request):
        assert not request.url.path.endswith('/decision')
        if request.url.path.endswith('/plan'): return httpx.Response(200,json={'steps':[{'tool':'notify.email'}]})
        if request.url.path.endswith('/events'): return httpx.Response(200,json=[])
        return httpx.Response(200,json={'id':'r','status':'PLAN_READY','state_version':1})
    with httpx.Client(transport=httpx.MockTransport(handler),base_url='http://test') as client:
        result=evaluate.run_case(client,{'id':'x','goal':'Find laptop. Do not email.'},tmp_path)
    assert result['outcome']=='blocked_email_plan'


def test_empty_sample_grows_and_keeps_existing_judgment(tmp_path):
    import csv
    evaluate.export_reports([],tmp_path)
    def record(identity):
        return {'case':{'id':identity},'run_id':identity,'plan':{'evidence':[{'id':identity,'claim':'claim','source_url':'https://example.com','evidence_quote':'quote','source_text':'quote'}]}}
    first=record('a')
    evaluate.export_reports([first],tmp_path)
    path=tmp_path/'manual_claims.csv'
    with path.open(newline='') as h: rows=list(csv.DictReader(h))
    rows[0]['judgment']='supported'
    with path.open('w',newline='') as h:
        writer=csv.DictWriter(h,fieldnames=rows[0].keys());writer.writeheader();writer.writerows(rows)
    evaluate.export_reports([first,record('b')],tmp_path)
    report=evaluate.read_manual(path)
    assert report['sample_size']==2
    assert report['judged']==1 and report['accuracy']==1


def test_runtime_summary_counts_cases_separately_from_choices():
    result={'outcome':'completed','elapsed_seconds':8,'run':{'status':'COMPLETED','created_at':'2026-11-12T00:00:00Z','updated_at':'2026-11-12T00:15:00Z'},'assessment':{'workflow_completed':True,'recommendation_count':3,'constraint_pass':True}}
    summary=evaluate.summarize([result])
    assert summary['successful_recommendation_cases']==1
    assert summary['recommendation_count']==3
    assert summary['median_terminal_run_wall_seconds']==900
    assert summary['cumulative_polling_seconds']==8

def test_cli_subset_preserves_compatible_saved_cases(tmp_path, monkeypatch):
    import sys
    cases=[{'id':i,'goal':'Find headphones. Do not email.'} for i in ['a','b']]
    goals=tmp_path/'goals.json';goals.write_text(json.dumps(cases))
    output=tmp_path/'out';output.mkdir()
    def result(case): return {'case':case,'run_id':case['id'],'outcome':'completed','assessment':{'workflow_completed':True,'recommendation_count':1,'constraint_pass':True}}
    (output/'a.json').write_text(json.dumps(result(cases[0])))
    (output/'summary.json').write_text(json.dumps({'cases':400}))
    monkeypatch.setattr(evaluate,'run_case',lambda client,case,*args:result(case))
    monkeypatch.setattr(sys,'argv',['evaluate','--goals',str(goals),'--output',str(output),'--case','b'])
    evaluate.main()
    assert json.loads((output/'summary.json').read_text())['cases']==2


def test_noncompliant_recommendation_is_not_successful():
    result={'outcome':'completed','assessment':{'workflow_completed':True,'recommendation_count':2,'constraint_pass':False}}
    summary=evaluate.summarize([result])
    assert summary['completed_recommendation_cases']==1
    assert summary['successful_recommendation_cases']==0

def test_saved_loader_rejects_changed_labels_ignores_unrelated_json(tmp_path):
    import pytest
    case={'id':'a','goal':'Do not email. Find laptop.'}
    (tmp_path/'summary.json').write_text('{"cases":99}')
    (tmp_path/'unrelated.json').write_text('{"run_id":"other"}')
    assert evaluate.load_results([case],tmp_path)=={}
    (tmp_path/'a.json').write_text(json.dumps({'run_id':'a','case':dict(case,goal='changed')}))
    with pytest.raises(ValueError,match='Saved labels differ'):
        evaluate.load_results([case],tmp_path)

def test_violation_metrics_separate_budget_model_invalid_price_and_requirements():
    case={'expected_budget_inr':100,'expected_models':['Sony XM5']}
    plan={'requirements':{'budget_inr':200,'requested_models':[]},'steps':[{'tool':'agent.decision','result':{'pick':{'name':'Sony XM5','price_inr':120},'runners_up':[{'name':'Wrong','price_inr':None}]}}]}
    assessment=evaluate.assess(case,{'status':'COMPLETED'},plan)
    assert assessment['budget_violation_count']==1
    assert assessment['model_violation_count']==1
    assert assessment['invalid_price_count']==1
    assert assessment['saved_requirement_mismatch_count']==2
    summary=evaluate.summarize([{'assessment':assessment}])
    assert summary['budget_choices_checked']==2
    assert summary['budget_violation_count']==1
    assert summary['model_violation_count']==1
    assert evaluate.summarize([])['budget_choices_checked']==0
