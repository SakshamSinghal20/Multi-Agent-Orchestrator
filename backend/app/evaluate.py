"""Sequential, resumable API evaluations. No approval of side-effect tools."""
import argparse
import csv
import hashlib
import json
import math
import re
import statistics
import random
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.constraints import model_matches
from app.evidence import valid_evidence
from app.performance import summarize_events

TERMINAL = {'COMPLETED', 'REJECTED', 'PLANNING_FAILED', 'EXECUTION_FAILED', 'ABORTED'}


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)


def assess(case, run, plan):
    requirements = plan.get('requirements') or {}
    violations = []
    budget = case.get('expected_budget_inr')
    models = case.get('expected_models', [])
    if requirements.get('budget_inr') != budget:
        violations.append('saved requirements budget differs from case label')
    requested = requirements.get('requested_models', [])
    if any(not any(model_matches(str(x), m) and model_matches(m, str(x)) for x in requested) for m in models):
        violations.append('saved requirements omit named model')
    requirement_mismatches = list(violations)
    budget_violations, model_violations, invalid_prices = [], [], []
    choices = []
    for step in plan.get('steps', []):
        if step.get('tool') != 'agent.decision':
            continue
        result = step.get('result') or {}
        if isinstance(result.get('pick'), dict):
            choices.append(result['pick'])
        choices.extend(x for x in result.get('runners_up', []) if isinstance(x, dict))
    for choice in choices:
        name = str(choice.get('name', choice.get('product', '')))
        price = choice.get('price_inr')
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
            invalid_prices.append(f'{name}: price missing, nonfinite, or nonpositive')
        elif budget is not None and price > budget:
            budget_violations.append(f'{name}: price {price} exceeds labeled budget {budget}')
        if models and not any(model_matches(name, m) for m in models):
            model_violations.append(f'{name}: differs from labeled named model')
    violations.extend(invalid_prices + budget_violations + model_violations)
    return {'workflow_completed': run.get('status') == 'COMPLETED', 'recommendation_count': len(choices),
            'constraint_pass': not violations if choices else None, 'violations': violations,
            'budget_choices_checked': len(choices) if budget is not None else 0,
            'model_choices_checked': len(choices) if models else 0,
            'budget_violations': budget_violations, 'budget_violation_count': len(budget_violations),
            'model_violations': model_violations, 'model_violation_count': len(model_violations),
            'invalid_prices': invalid_prices, 'invalid_price_count': len(invalid_prices),
            'saved_requirement_mismatches': requirement_mismatches,
            'saved_requirement_mismatch_count': len(requirement_mismatches)}


def drain_terminal_metrics(client, prefix, data, deadline):
    """Allow the worker's finally block to persist its final invocation snapshot."""
    terminal_events = {'RUN_COMPLETED', 'PLANNING_FAILED', 'EXECUTION_FAILED', 'ABORTED', 'PLAN_REJECTED', 'STEP_REJECTED'}
    def complete(events):
        final_index = max((i for i, event in enumerate(events) if event.get('event_type') in terminal_events), default=None)
        if final_index is None:
            return False
        kind = events[final_index].get('event_type')
        if kind in {'PLAN_REJECTED', 'STEP_REJECTED'}:
            # An operator rejection schedules no new invocation. Its preceding
            # planning/approval-pause invocation owns the final worker snapshot.
            pause = 'PLAN_SAVED' if kind == 'PLAN_REJECTED' else 'APPROVAL_REQUESTED'
            final_index = max((i for i, event in enumerate(events[:final_index])
                               if event.get('event_type') == pause), default=-1)
        return any(event.get('event_type') == 'WORKER_METRICS' for event in events[final_index + 1:])
    events = data.get('events', [])
    if not any(event.get('event_type') in terminal_events | {'WORKER_METRICS'} for event in events):
        data['final_metrics_complete'] = None  # legacy or unknown instrumentation
        return
    data['final_metrics_complete'] = complete(events)
    end = min(deadline, time.monotonic() + 1)
    while not data['final_metrics_complete']:
        remaining = end - time.monotonic()
        if remaining <= 0:
            break
        try:
            response = client.get(prefix + '/events', timeout=remaining)
            response.raise_for_status()
            data['events'] = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            data['metrics_drain_error'] = str(exc)
            break  # preserve the already determined terminal outcome
        data['final_metrics_complete'] = complete(data['events'])
        if not data['final_metrics_complete']:
            time.sleep(min(.05, max(0, end - time.monotonic())))


def run_case(client, case, output, timeout=1800, interval=2):
    validate_cases([case])
    if timeout <= 0 or interval < 0:
        raise ValueError("timeout must be positive and interval nonnegative")
    output.mkdir(parents=True, exist_ok=True)
    path = output / (case['id'] + '.json')
    data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'case': case, 'attempts': []}
    if data.get('case', case) != case:
        raise ValueError('Case labels changed; use a fresh output directory')
    data['case'] = case
    data.pop('assessment', None)
    data.pop('outcome', None)
    data.pop('final_metrics_complete', None)
    data.pop('metrics_drain_error', None)
    attempt = {'started_at': now()}
    data.setdefault('attempts', []).append(attempt)
    start = time.monotonic()
    try:
        if not data.get('run_id'):
            response = client.post('/api/v1/runs', json={'goal': case['goal']})
            response.raise_for_status()
            data['run_id'] = response.json()['id']
            save(path, data)  # persist before any subsequent request
        prefix = '/api/v1/runs/' + data['run_id']
        while True:
            response = client.get(prefix)
            response.raise_for_status()
            run = data['run'] = response.json()
            response = client.get(prefix + '/plan')
            if response.status_code == 404:
                plan = data.get('plan', {})
            else:
                response.raise_for_status()
                plan = data['plan'] = response.json()
            response = client.get(prefix + '/events')
            response.raise_for_status()
            data['events'] = response.json()
            status = run['status']
            save(path, data)
            if status in TERMINAL:
                expected = case.get('expected_outcome', 'recommendation')
                data['outcome'] = ('expected_rejection' if expected == 'rejected' and status == 'REJECTED' else
                                   'expected_failure' if expected == 'no_recommendation' and status in {'PLANNING_FAILED','EXECUTION_FAILED'}
                                   and case.get('expected_failure_pattern') and re.search(case['expected_failure_pattern'], str(run.get('error') or ''), re.I) else
                                   'completed' if status == 'COMPLETED' and expected != 'rejected' else 'unexpected_failure')
                data['assessment'] = assess(case, run, plan)
                if expected == 'no_recommendation' and data['assessment']['recommendation_count']:
                    data['outcome'] = 'unexpected_recommendation'
                elif expected == 'no_recommendation' and status == 'COMPLETED':
                    data['outcome'] = 'unverified_no_recommendation'
                elif expected == 'recommendation' and status == 'COMPLETED' and not data['assessment']['recommendation_count']:
                    data['outcome'] = 'missing_recommendation'
                drain_terminal_metrics(client, prefix, data, start + timeout)
                break
            if status == 'AWAITING_APPROVAL':
                data['outcome'] = 'blocked_approval'  # never approve email or any side effect
                break
            if time.monotonic() - start >= timeout:
                data['outcome'] = 'timeout'
                break
            if status == 'PLAN_READY':
                if any(s.get('tool') == 'notify.email' for s in plan.get('steps', [])):
                    data['outcome'] = 'blocked_email_plan'
                    break
                response = client.post(prefix + '/decision', json={
                    'decision': 'reject' if case.get('expected_outcome') == 'rejected' else 'confirm',
                    'expected_version': run['state_version']})
                if response.status_code != 409:
                    response.raise_for_status()
            time.sleep(interval)
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        data['outcome'] = 'runner_error'
        attempt['error'] = str(exc)
    finally:
        attempt.update(ended_at=now(), elapsed_seconds=time.monotonic() - start)
        data['elapsed_seconds'] = sum(a.get('elapsed_seconds', 0) for a in data['attempts'])
        save(path, data)
    return data


def validate_cases(cases):
    ids = [c.get('id', '') for c in cases]
    if any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', item) for item in ids) or len(set(ids)) != len(ids):
        raise ValueError('Case IDs must be unique safe filenames')


def claim_coverage(result):
    covered = total = 0
    for step in result.get('plan', {}).get('steps', []):
        tool = step.get('tool')
        if tool not in {'agent.specs', 'agent.review'}:
            continue
        for product in (step.get('result') or {}).get('products', []):
            identity = product.get('product_id', '')
            if tool == 'agent.specs':
                for spec in product.get('specs', []):
                    if spec.get('status') == 'unknown' or str(spec.get('value', '')).strip().lower() in {'', 'unknown'}:
                        continue
                    total += 1
                    covered += any(valid_evidence(e, identity, spec['value']) for e in spec.get('evidence', []))
            else:
                for point in product.get('pros', []) + product.get('cons', []):
                    total += 1
                    covered += bool(point.get('evidence') and valid_evidence(point['evidence'], identity, point.get('point', '')))
    return covered, total


def summarize(results):
    assessed = [r['assessment'] for r in results if 'assessment' in r]
    checked = [a for a in assessed if a['constraint_pass'] is not None]
    durations = []
    for result in results:
        run = result.get('run', {})
        if run.get('status') in TERMINAL and run.get('created_at') and run.get('updated_at'):
            durations.append((datetime.fromisoformat(run['updated_at'].replace('Z', '+00:00')) - datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))).total_seconds())
    return {**performance_summary(results), 'cases': len(results), 'completed_recommendation_cases': sum(r.get('outcome') == 'completed' for r in results),
            'successful_recommendation_cases': sum(r.get('outcome') == 'completed' and r.get('assessment', {}).get('constraint_pass') is True for r in results),
            'median_terminal_run_wall_seconds': statistics.median(durations) if durations else None,
            'cumulative_polling_seconds': sum(r.get('elapsed_seconds', 0) for r in results), 'workflow_completed': sum(a['workflow_completed'] for a in assessed),
            'recommendation_count': sum(a['recommendation_count'] for a in assessed),
            'expected_failures': sum(r.get('outcome') == 'expected_failure' for r in results),
            'expected_rejections': sum(r.get('outcome') == 'expected_rejection' for r in results),
            'expected_no_recommendation': sum(r.get('outcome') == 'expected_no_recommendation' for r in results),
            'unexpected_failures': sum(r.get('outcome') not in {'completed','expected_failure','expected_rejection','expected_no_recommendation'} for r in results),
            'constraint_cases_checked': len(checked),
            **{key: [{'case_id': r.get('case', {}).get('id'), 'violation': item} for r in results for item in r.get('assessment', {}).get(key, [])] for key in ('budget_violations', 'model_violations', 'invalid_prices', 'saved_requirement_mismatches')},
            **{key: sum(a.get(key, 0) for a in assessed) for key in ('budget_choices_checked', 'model_choices_checked', 'budget_violation_count', 'model_violation_count', 'invalid_price_count', 'saved_requirement_mismatch_count')},
            'constraint_pass_rate': sum(a['constraint_pass'] for a in checked) / len(checked) if checked else None}


def result_performance(result):
    measurement = summarize_events(result.get('events', []))
    if result.get('final_metrics_complete') is False:
        measurement['worker_wall_seconds'] = None
        measurement['worker_pickup_seconds'] = None
    return measurement


def performance_summary(results):
    measurements = [result_performance(r) for r in results]
    totals = summarize_events([event for result in results for event in result.get('events', [])])
    followups = [item for r in results for step in r.get('plan', {}).get('steps', [])
                 if step.get('tool') == 'agent.specs'
                 for item in (step.get('result') or {}).get('followups', [])]
    attempted = [item for item in followups if item.get('searches', 0) > 0 or item.get('model_calls', 0) > 0
                 or ('searches' not in item and 'model_calls' not in item and item.get('status') != 'budget_exhausted')]
    resolved = sum(item.get('status') == 'resolved' for item in attempted)
    report = {'operations': totals['operations'], 'cache': totals['cache'],
              'performance_measured_cases': sum(p['available'] for p in measurements),
              'performance_incomplete_cases': sum(r.get('final_metrics_complete') is False for r in results),
              'followups_attempted': len(attempted), 'followups_resolved': resolved,
              'followups_budget_skipped': sum(item.get('status') == 'budget_exhausted' and item not in attempted for item in followups),
              'followup_resolution_rate': resolved / len(attempted) if attempted else None,
              'followup_statuses': {status: sum(item.get('status') == status for item in followups)
                                    for status in ('resolved', 'conflicting', 'unknown', 'failed', 'budget_exhausted')}}
    for metric in ('worker_wall_seconds', 'worker_pickup_seconds', 'user_wait_seconds'):
        values = [p[metric] for p in measurements if p[metric] is not None]
        report['total_' + metric] = sum(values) if values else None
        report['median_' + metric] = statistics.median(values) if values else None
        report[metric + '_measured_cases'] = len(values)
    return report


def terminal_duration(result):
    run = result.get('run', {})
    if run.get('status') not in TERMINAL or not run.get('created_at') or not run.get('updated_at'):
        return None
    try:
        value = (datetime.fromisoformat(run['updated_at'].replace('Z', '+00:00')) -
                 datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))).total_seconds()
        return value if value >= 0 else None
    except (ValueError, TypeError):
        return None


def _comparison(before, after, lower_is_better=False):
    relative = None
    if before is not None and after is not None and before > 0 and after > 0:
        relative = (before - after) / before if lower_is_better else (after - before) / before
    return {'before': before, 'after': after, 'relative_improvement': relative}


def compare_baseline(results, baseline):
    matched, excluded, comparisons = [], [], {}
    before_results, after_results = [], []
    for result in sorted(results, key=lambda r: r['case']['id']):
        case = result['case']; identity = case['id']; path = baseline / (identity + '.json')
        if not path.exists():
            excluded.append({'case_id': identity, 'reason': 'missing baseline case'})
            continue
        before = json.loads(path.read_text(encoding='utf-8'))
        def labels(value):
            return {k: v for k, v in value.items() if k == 'goal' or k.startswith('expected_')}
        if labels(before.get('case', {})) != labels(case):
            excluded.append({'case_id': identity, 'reason': 'goal or expected labels differ'})
            continue
        matched.append(identity); before_results.append(before); after_results.append(result)
        old = result_performance(before); new = result_performance(result)
        comparisons[identity] = {'terminal_run_wall_seconds': _comparison(terminal_duration(before), terminal_duration(result), True)}
        for metric in ('worker_wall_seconds', 'worker_pickup_seconds', 'user_wait_seconds'):
            comparisons[identity][metric] = _comparison(old[metric], new[metric], True)
        for metric in ('constraint_pass_rate', 'followup_resolution_rate'):
            comparisons[identity][metric] = _comparison(summarize([before])[metric], summarize([result])[metric])
        old_c, old_t = claim_coverage(before); new_c, new_t = claim_coverage(result)
        comparisons[identity]['claim_evidence_coverage'] = _comparison(old_c / old_t if old_t else None, new_c / new_t if new_t else None)
    return {'matched_cases': matched, 'excluded_cases': excluded, 'per_case': comparisons,
            'before_summary': summarize(before_results), 'after_summary': summarize(after_results),
            'manual_accuracy': {'before': None, 'after': None},
            'notes': 'Terminal wall time includes user waits. Worker wall time sums measured invocations. Mechanical evidence coverage is not factual accuracy; manual accuracy is unmeasured.'}


def claims_in(value):
    if isinstance(value, dict):
        if all(k in value for k in ('claim', 'source_url', 'evidence_quote', 'source_text')):
            yield value
        else:
            for child in value.values():
                yield from claims_in(child)
    elif isinstance(value, list):
        for child in value:
            yield from claims_in(child)


def export_reports(results, output, seed=42, sample_size=30, baseline=None):
    output.mkdir(parents=True, exist_ok=True)
    summary = summarize(results)
    rows = []
    for result in results:
        seen = set()
        for evidence in claims_in(result.get('plan', {})):
            key = evidence.get('id') or hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
            if key in seen:
                continue
            seen.add(key)
            rows.append({'case_id': result['case']['id'], 'run_id': result['run_id'], 'evidence_id': key,
                         **{k: evidence.get(k, '') for k in ('claim','source_url','evidence_quote','source_text')},
                         'judgment': '', 'notes': ''})
    covered = sum(bool(r['source_url'] and r['evidence_quote'] and r['evidence_quote'] in r['source_text']) for r in rows)
    coverage = [claim_coverage(r) for r in results]
    total = sum(t for c, t in coverage)
    summary['claims_total'] = total
    summary['claims_with_bound_evidence'] = sum(c for c, t in coverage)
    summary['claim_evidence_coverage'] = sum(c for c, t in coverage) / total if total else None
    summary['mechanical_evidence_records'] = len(rows)
    summary['mechanical_quote_coverage'] = covered / len(rows) if rows else None
    summary['manual_accuracy'] = None
    save(output / 'summary.json', summary)
    (output / 'summary.md').write_text('# Evaluation summary\n\n' + '\n'.join(f'- {k}: {v if v is not None else "not measured"}' for k,v in summary.items()) + '\n\nMechanical quote coverage does not establish factual accuracy.\n', encoding='utf-8')
    sample_path = output / 'manual_claims.csv'
    # Keep prior judgments and append newly available claims up to the sample cap.
    existing = []
    if sample_path.exists():
        with sample_path.open(newline='', encoding='utf-8') as handle:
            existing = list(csv.DictReader(handle))
    present = {(r['case_id'], r['evidence_id']) for r in existing}
    rows = [r for r in rows if (r['case_id'], r['evidence_id']) not in present]
    rows.sort(key=lambda r: (r['case_id'], r['evidence_id']))
    random.Random(seed).shuffle(rows)
    samples = existing + rows[:max(0, sample_size - len(existing))]
    with sample_path.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=['case_id','run_id','evidence_id','claim','source_url','evidence_quote','source_text','judgment','notes'])
        writer.writeheader()
        writer.writerows(samples)
    if baseline is not None:
        comparison = compare_baseline(results, baseline)
        save(output / 'comparison.json', comparison)
        lines = ['# Baseline comparison', '', comparison['notes'], '',
                 f"Matched cases: {len(comparison['matched_cases'])}", '',
                 '| Case | Metric | Before | After | Relative improvement |', '|---|---|---|---|---|']
        for identity, metrics in comparison['per_case'].items():
            for metric, values in metrics.items():
                rendered = [str(values[key]) if values[key] is not None else 'not measured' for key in ('before', 'after', 'relative_improvement')]
                lines.append('| ' + ' | '.join([identity, metric, *rendered]) + ' |')
        lines.extend(['', 'Excluded cases: ' + json.dumps(comparison['excluded_cases'])])
        (output / 'comparison.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return summary


def read_manual(path):
    with path.open(newline='', encoding='utf-8') as handle:
        rows = list(csv.DictReader(handle))
    invalid = [r['judgment'] for r in rows if r['judgment'] not in {'','supported','unsupported','uncertain'}]
    if invalid:
        raise ValueError('Judgment must be blank, supported, unsupported, or uncertain')
    judged = [r for r in rows if r['judgment'] in {'supported','unsupported'}]
    return {'sample_size':len(rows), 'judged':len(judged), 'uncertain':sum(r['judgment']=='uncertain' for r in rows),
            'accuracy':sum(r['judgment']=='supported' for r in judged)/len(judged) if judged else None}


def load_results(cases, output):
    results = {}
    for case in sorted(cases, key=lambda c: c['id']):
        path = output / (case['id'] + '.json')
        if not path.exists():
            continue
        saved = json.loads(path.read_text(encoding='utf-8'))
        if saved.get('case') != case:
            raise ValueError(f"Saved labels differ for {case['id']}; use a fresh output directory")
        if not saved.get('run_id'):
            continue
        results[case['id']] = saved
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8000')
    parser.add_argument('--goals', type=Path, default=Path(__file__).parents[1] / 'evals/goals.json')
    parser.add_argument('--output', type=Path, default=Path('eval-results'))
    parser.add_argument('--timeout', type=float, default=1800)
    parser.add_argument('--interval', type=float, default=2)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--case', action='append', help='Run only these case IDs')
    parser.add_argument('--baseline', type=Path, help='Prior output directory; compare identical goal and expected labels')
    parser.add_argument('--report-only', action='store_true', help='Regenerate reports from saved files without API calls')
    parser.add_argument('--manual', type=Path, help='Read completed manual CSV only; makes no API calls')
    args = parser.parse_args()
    if args.manual:
        print(json.dumps(read_manual(args.manual), indent=2))
        return
    cases = json.loads(args.goals.read_text(encoding='utf-8-sig'))
    try:
        validate_cases(cases)
        if args.timeout <= 0 or args.interval < 0:
            raise ValueError('timeout must be positive and interval nonnegative')
    except ValueError as exc:
        parser.error(str(exc))
    all_cases = cases
    try:
        results_by_id = load_results(all_cases, args.output)
    except ValueError as exc:
        parser.error(str(exc))
    if args.case:
        cases = [c for c in cases if c['id'] in args.case]
    if not cases:
        parser.error('No matching cases')
    if any('do not email' not in c['goal'].lower() for c in cases):
        parser.error('Every case must explicitly say Do not email')
    def report():
        return export_reports([results_by_id[key] for key in sorted(results_by_id)], args.output, args.seed, baseline=args.baseline)

    if args.report_only:
        print(json.dumps(report(), indent=2))
        return

    with httpx.Client(base_url=args.base_url, timeout=30) as client:
        try:
            for case in cases:
                results_by_id[case['id']] = run_case(client, case, args.output, args.timeout, args.interval)
                report()
        except KeyboardInterrupt:
            results_by_id.update(load_results(all_cases, args.output))
            report()
            raise
    print(json.dumps(report(), indent=2))


if __name__ == '__main__':
    main()
