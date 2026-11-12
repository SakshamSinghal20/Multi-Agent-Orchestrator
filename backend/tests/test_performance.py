import json

from app import evaluate


def event(kind, second=0, payload=None):
    return {'event_type': kind, 'occurred_at': f'2026-11-12T00:00:{second:02d}Z', 'payload': payload or {}}


def record(identity='a', goal='Same goal', wall=5):
    return {'case': {'id': identity, 'goal': goal, 'expected_budget_inr': 100}, 'run_id': identity,
            'run': {'status': 'COMPLETED', 'created_at': '2026-11-12T00:00:00Z', 'updated_at': '2026-11-12T00:00:20Z'},
            'events': [event('WORKER_METRICS', payload={'session_id': identity, 'wall_seconds': wall, 'worker_pickup_seconds': 1,
                'metrics': {'operations': {'search': {'calls': 2, 'seconds': 3, 'errors': 1}}, 'cache': {'hits': 1, 'misses': 2}}})],
            'plan': {'steps': [{'tool': 'agent.specs', 'result': {'followups': [
                {'product_id': 'p', 'criterion': 'RAM', 'status': 'resolved'},
                {'product_id': 'p', 'criterion': 'weight', 'status': 'unknown'}]}}]}}


def test_invocation_metrics_deduplicate_sessions_and_count_errors():
    from app.performance import summarize_events
    events = record()['events'] * 2 + record('b', wall=2)['events']
    result = summarize_events(events)
    assert result['available'] is True
    assert result['worker_wall_seconds'] == 7
    assert result['worker_pickup_seconds'] == 2
    assert result['operations']['search'] == {'calls': 4, 'seconds': 6, 'errors': 2}
    assert result['cache'] == {'hits': 2, 'misses': 4, 'coalesced': 0, 'evictions': 0}
    json.dumps(result, allow_nan=False)


def test_legacy_unknowns_and_completed_waits_exclude_open_waits():
    from app.performance import summarize_events
    result = summarize_events([event('PLAN_SAVED', 1)])
    assert result['available'] is False
    assert result['worker_wall_seconds'] is None
    assert result['operations'] is None
    assert result['user_wait_seconds'] is None
    events = [event('PLAN_SAVED', 1), event('PLAN_REJECTED', 4),
              event('APPROVAL_REQUESTED', 6, {'step_id': 's'}), event('STEP_APPROVED', 10, {'step_id': 's'}),
              event('APPROVAL_REQUESTED', 12)]
    assert summarize_events(events)['user_wait_seconds'] == 7


def test_evaluation_reports_work_followups_and_unknown_accuracy(tmp_path):
    summary = evaluate.export_reports([record()], tmp_path)
    assert summary['total_worker_wall_seconds'] == 5
    assert summary['median_worker_wall_seconds'] == 5
    assert summary['median_terminal_run_wall_seconds'] == 20
    assert summary['followups_attempted'] == 2
    assert summary['followups_resolved'] == 1
    assert summary['followup_resolution_rate'] == .5
    assert summary['manual_accuracy'] is None


def test_comparison_matches_labels_not_only_ids_and_preserves_unknowns(tmp_path):
    (tmp_path / 'a.json').write_text(json.dumps(record(wall=10)))
    (tmp_path / 'b.json').write_text(json.dumps(record('b', goal='Old goal')))
    old = record('legacy'); old.pop('events')
    (tmp_path / 'legacy.json').write_text(json.dumps(old))
    result = evaluate.compare_baseline([record(), record('b', goal='New goal'), record('legacy')], tmp_path)
    assert result['matched_cases'] == ['a', 'legacy']
    assert result['excluded_cases'][0]['case_id'] == 'b'
    assert result['per_case']['a']['worker_wall_seconds']['relative_improvement'] == .5
    assert result['per_case']['legacy']['worker_wall_seconds']['relative_improvement'] is None
    assert result['manual_accuracy'] == {'before': None, 'after': None}


def test_export_baseline_files_and_operation_totals(tmp_path):
    baseline = tmp_path / 'baseline'; baseline.mkdir()
    (baseline / 'a.json').write_text(json.dumps(record(wall=10)))
    output = tmp_path / 'after'
    summary = evaluate.export_reports([record()], output, baseline=baseline)
    assert summary['operations']['search']['errors'] == 1
    assert summary['cache']['hits'] == 1
    comparison = json.loads((output / 'comparison.json').read_text())
    assert comparison['matched_cases'] == ['a']
    assert 'worker_wall_seconds' in (output / 'comparison.md').read_text()


def test_cli_report_only_reads_saved_cases_without_running(tmp_path, monkeypatch):
    import sys
    saved = record(); saved['case']['goal'] = 'Do not email. Find laptop.'
    goals = tmp_path / 'goals.json'; goals.write_text(json.dumps([saved['case']]))
    output = tmp_path / 'out'; output.mkdir()
    (output / 'a.json').write_text(json.dumps(saved))
    def forbidden(*args, **kwargs):
        raise AssertionError('Offline reporting must not start an evaluation')
    monkeypatch.setattr(evaluate, 'run_case', forbidden)
    monkeypatch.setattr(sys, 'argv', ['evaluate', '--goals', str(goals), '--output', str(output), '--report-only'])
    evaluate.main()
    assert json.loads((output / 'summary.json').read_text())['cases'] == 1


def test_terminal_snapshot_drains_final_worker_metrics_without_new_run(tmp_path):
    import httpx
    calls = []
    planning = record()['events'][0]
    terminal = event('RUN_COMPLETED', 10)
    final = event('WORKER_METRICS', 11, {'session_id': 'execution', 'wall_seconds': 7,
        'worker_pickup_seconds': 0, 'metrics': {'operations': {}, 'cache': {}}})
    snapshots = iter([[planning, terminal], [planning, terminal, final]])
    def handler(request):
        calls.append((request.method, request.url.path))
        assert request.method == 'GET'
        if request.url.path.endswith('/events'):
            return httpx.Response(200, json=next(snapshots))
        if request.url.path.endswith('/plan'):
            return httpx.Response(200, json={'steps': []})
        return httpx.Response(200, json={'status': 'COMPLETED'})
    case = {'id': 'a', 'goal': 'Do not email.'}
    (tmp_path / 'a.json').write_text(json.dumps({'case': case, 'run_id': 'saved'}))
    with httpx.Client(transport=httpx.MockTransport(handler), base_url='http://test') as client:
        result = evaluate.run_case(client, case, tmp_path, interval=0)
    assert result['outcome'] == 'missing_recommendation'
    assert result['final_metrics_complete'] is True
    assert evaluate.performance_summary([result])['total_worker_wall_seconds'] == 12
    assert calls.count(('GET', '/api/v1/runs/saved/events')) == 2


def test_terminal_failure_metrics_grace_is_bounded_by_existing_timeout(tmp_path, monkeypatch):
    import httpx
    terminal = event('PLANNING_FAILED', 10)
    tick = iter([0, 2, 2, 2, 2, 2])
    monkeypatch.setattr(evaluate.time, 'monotonic', lambda: next(tick))
    def handler(request):
        if request.url.path.endswith('/events'):
            return httpx.Response(200, json=[terminal])
        if request.url.path.endswith('/plan'):
            return httpx.Response(404)
        if request.method == 'POST':
            return httpx.Response(200, json={'id': 'r'})
        return httpx.Response(200, json={'status': 'PLANNING_FAILED'})
    with httpx.Client(transport=httpx.MockTransport(handler), base_url='http://test') as client:
        result = evaluate.run_case(client, {'id': 'a', 'goal': 'Do not email.'}, tmp_path, timeout=1)
    assert result['outcome'] == 'unexpected_failure'
    assert result['final_metrics_complete'] is False
    assert evaluate.performance_summary([result])['total_worker_wall_seconds'] is None


def test_followup_budget_skips_are_not_attempts():
    result = record()
    result['plan']['steps'][0]['result']['followups'].extend([
        {'status': 'budget_exhausted', 'searches': 0, 'model_calls': 0},
        {'status': 'failed', 'searches': 1, 'model_calls': 0}])
    summary = evaluate.performance_summary([result])
    assert summary['followups_attempted'] == 3
    assert summary['followups_budget_skipped'] == 1
    assert summary['followup_resolution_rate'] == 1 / 3


def test_incomplete_final_metrics_do_not_become_a_speedup(tmp_path):
    old = record(wall=10)
    (tmp_path / 'a.json').write_text(json.dumps(old))
    after = record(wall=1); after['final_metrics_complete'] = False
    summary = evaluate.performance_summary([after])
    assert summary['total_worker_wall_seconds'] is None
    assert summary['performance_incomplete_cases'] == 1
    compared = evaluate.compare_baseline([after], tmp_path)['per_case']['a']['worker_wall_seconds']
    assert compared['after'] is None
    assert compared['relative_improvement'] is None


def test_operator_rejections_keep_preceding_worker_metrics_without_drain(tmp_path):
    import httpx
    for terminal, pause in [('PLAN_REJECTED', 'PLAN_SAVED'), ('STEP_REJECTED', 'APPROVAL_REQUESTED')]:
        metrics = record()['events'][0]
        events = [event(pause), metrics, event(terminal, 10)]
        def forbidden(request):
            raise AssertionError('Operator rejection schedules no worker metrics to drain')
        data = {'events': events}
        with httpx.Client(transport=httpx.MockTransport(forbidden), base_url='http://test') as client:
            evaluate.drain_terminal_metrics(client, '/runs/r', data, evaluate.time.monotonic() + 1)
        assert data['final_metrics_complete'] is True
        assert evaluate.result_performance(data)['worker_wall_seconds'] == 5
