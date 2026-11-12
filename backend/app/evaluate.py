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
    return {'cases': len(results), 'completed_recommendation_cases': sum(r.get('outcome') == 'completed' for r in results),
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


def export_reports(results, output, seed=42, sample_size=30):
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
        return export_reports([results_by_id[key] for key in sorted(results_by_id)], args.output, args.seed)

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
