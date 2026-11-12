"""Aggregate persisted invocation measurements without inventing legacy timings."""
import math
from datetime import datetime


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _timestamp(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError, AttributeError):
        return None


def summarize_events(events: list[dict]) -> dict:
    """Sum one snapshot per session; only closed user waits have known durations."""
    sessions = set()
    operations = {}
    cache = dict.fromkeys(('hits', 'misses', 'coalesced', 'evictions'), 0)
    wall, pickup, waits = [], [], []
    pending = {}
    ordered = sorted(events, key=lambda e: _timestamp(e.get('occurred_at')) or 0)
    for event in ordered:
        kind, payload = event.get('event_type'), event.get('payload') or {}
        if kind == 'WORKER_METRICS':
            session = payload.get('session_id')
            if not session or session in sessions:
                continue
            sessions.add(session)
            for key, values in [('wall_seconds', wall), ('worker_pickup_seconds', pickup)]:
                if _number(payload.get(key)):
                    values.append(payload[key])
            metrics = payload.get('metrics') or {}
            for category, values in (metrics.get('operations') or {}).items():
                total = operations.setdefault(category, {'calls': 0, 'seconds': 0, 'errors': 0})
                for key in total:
                    if _number(values.get(key)):
                        total[key] += values[key]
            for key in cache:
                value = (metrics.get('cache') or {}).get(key)
                if _number(value):
                    cache[key] += value
        timestamp = _timestamp(event.get('occurred_at'))
        if timestamp is None:
            continue
        if kind in {'PLAN_SAVED', 'APPROVAL_REQUESTED'}:
            key = ('plan', None) if kind == 'PLAN_SAVED' else ('approval', payload.get('step_id'))
            pending.setdefault(key, timestamp)
        elif kind in {'PLAN_CONFIRMED', 'PLAN_REJECTED', 'STEP_APPROVED', 'STEP_REJECTED'}:
            key = ('plan', None) if kind.startswith('PLAN_') else ('approval', payload.get('step_id'))
            started = pending.pop(key, None)
            if started is not None and timestamp >= started:
                waits.append(timestamp - started)
    return {'available': bool(sessions), 'worker_invocations': len(sessions),
            'worker_wall_seconds': sum(wall) if wall else None,
            'worker_pickup_seconds': sum(pickup) if pickup else None,
            'operations': operations if sessions else None, 'cache': cache if sessions else None,
            'user_wait_seconds': sum(waits) if waits else None,
            'completed_user_waits': len(waits), 'open_user_waits': len(pending)}
