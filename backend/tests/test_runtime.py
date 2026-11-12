import json
import threading

import pytest

from app import runtime


def test_cache_expires_isolates_runs_and_copies_mutable_values(monkeypatch):
    clock = [0]
    monkeypatch.setattr(runtime.time, 'monotonic', lambda: clock[0])
    loaded = []
    def load():
        loaded.append(1)
        return [{'value': len(loaded)}]
    with runtime.research_session('one') as session:
        first = runtime.cached('test', 'key', load, ttl=10)
        first[0]['value'] = 99
        assert runtime.cached('test', 'key', load) == [{'value': 1}]
        clock[0] = 10
        assert runtime.cached('test', 'key', load, ttl=10) == [{'value': 2}]
        assert session.snapshot()['cache']['hits'] == 1
        json.dumps(session.snapshot())
    with runtime.research_session('two'):
        assert runtime.cached('test', 'key', load) == [{'value': 3}]
    assert runtime.current_session() is None


def test_parallel_duplicate_loads_coalesce_and_context_is_propagated():
    entered = threading.Event()
    release = threading.Event()
    calls = []
    def load():
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return ['shared']
    with runtime.research_session('parallel') as session:
        from concurrent.futures import ThreadPoolExecutor
        from contextvars import copy_context
        import time
        with ThreadPoolExecutor() as pool:
            future = pool.submit(copy_context().run, lambda: runtime.bounded_map(
                lambda _: runtime.cached('test', 'same', load), range(6), max_workers=3))
            assert entered.wait(5)
            deadline = time.monotonic() + 5
            try:
                while session.snapshot()['cache']['coalesced'] < 2:
                    assert time.monotonic() < deadline
                    threading.Event().wait(.001)
            finally:
                release.set()
            assert future.result() == [['shared']] * 6
        assert calls == [1]
        results = runtime.bounded_map(lambda i: (runtime.current_session().run_id, i), range(5), 2)
        assert results == [('parallel', i) for i in range(5)]


def test_failures_empty_values_and_refresh_are_reloaded():
    with runtime.research_session('retry') as session:
        with pytest.raises(ValueError):
            runtime.cached('x', 'k', lambda: (_ for _ in ()).throw(ValueError('bad')))
        assert runtime.cached('x', 'k', lambda: []) == []
        assert runtime.cached('x', 'k', lambda: ['ok']) == ['ok']
        assert runtime.cached('x', 'k', lambda: ['new'], refresh=True) == ['new']
        with pytest.raises(ValueError), runtime.measure('network'):
            raise ValueError('bad')
        assert session.snapshot()['operations']['network']['errors'] == 1


def test_bounded_map_concurrency_and_order():
    barrier = threading.Barrier(3)
    def work(i):
        barrier.wait(timeout=5)
        return i * 2
    assert runtime.bounded_map(work, range(3), max_workers=3) == [0, 2, 4]
    assert runtime.bounded_map(work, [], max_workers=2) == []
    with pytest.raises(ValueError):
        runtime.bounded_map(work, [1], max_workers=0)


def test_lru_eviction_reloads_oldest_entry():
    with runtime.research_session('bounded') as session:
        for i in range(65):
            runtime.cached('lru', i, lambda i=i: [i])
        assert runtime.cached('lru', 0, lambda: ['reloaded']) == ['reloaded']
        assert session.snapshot()['cache']['evictions'] == 2


def test_browser_slot_releases_on_exception():
    with runtime.research_session('browser') as session:
        with pytest.raises(ValueError), runtime.browser_slot():
            raise ValueError('failure')
        with runtime.browser_slot():
            pass
        assert session.snapshot()['operations']['browser_wait']['calls'] == 2
