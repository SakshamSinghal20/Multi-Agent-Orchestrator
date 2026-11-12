"""Invocation-scoped research reuse, bounded I/O concurrency and timing."""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from copy import deepcopy
from datetime import datetime, timezone
import threading
import time


class SourceText(str):
    def __new__(cls, value, retrieved_at=None, source_kind='page'):
        obj = super().__new__(cls, value)
        obj.retrieved_at = retrieved_at or datetime.now(timezone.utc)
        obj.source_kind = source_kind
        return obj


class SearchHit(dict):
    def __init__(self, *args, retrieved_at=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.retrieved_at = retrieved_at or datetime.now(timezone.utc)
        self.source_kind = 'snippet'


def source_time(value, default=None):
    return getattr(value, 'retrieved_at', default)


class Session:
    def __init__(self, run_id):
        self.run_id = run_id
        self._lock = threading.RLock()
        self._entries = OrderedDict()
        self._flights = {}
        self._operations = {}
        self._cache = dict(hits=0, misses=0, coalesced=0, evictions=0)

    def snapshot(self):
        with self._lock:
            return deepcopy(dict(operations=self._operations, cache=self._cache))


_session = ContextVar('research_session', default=None)
_browser = threading.BoundedSemaphore(1)


def current_session():
    return _session.get()


@contextmanager
def research_session(run_id):
    session = Session(run_id)
    token = _session.set(session)
    try:
        yield session
    finally:
        _session.reset(token)


@contextmanager
def measure(category):
    session = current_session()
    started = time.perf_counter()
    error = 0
    try:
        yield
    except BaseException:
        error = 1
        raise
    finally:
        if session is not None:
            with session._lock:
                operation = session._operations.setdefault(category, dict(calls=0, seconds=0.0, errors=0))
                operation['calls'] += 1
                operation['seconds'] += time.perf_counter() - started
                operation['errors'] += error


@contextmanager
def browser_slot():
    with measure('browser_wait'):
        _browser.acquire()
    try:
        yield
    finally:
        _browser.release()


def cached(namespace, key, loader, ttl=300, cacheable=bool, refresh=False):
    session = current_session()
    if session is None:
        return loader()
    key = (namespace, key)
    while True:
        with session._lock:
            entry = session._entries.get(key)
            if not refresh and entry is not None and entry[0] > time.monotonic():
                session._entries.move_to_end(key)
                session._cache['hits'] += 1
                return deepcopy(entry[1])
            flight = session._flights.get(key)
            if flight is None:
                flight = session._flights[key] = threading.Event()
                session._cache['misses'] += 1
                break
            session._cache['coalesced'] += 1
        flight.wait()
        # A concurrent fresh fetch also satisfies an explicit refresh.
        refresh = False
    try:
        value = loader()
        if cacheable(value):
            with session._lock:
                session._entries[key] = (time.monotonic() + ttl, deepcopy(value))
                session._entries.move_to_end(key)
                if len(session._entries) > 64:
                    session._entries.popitem(last=False)
                    session._cache['evictions'] += 1
        return value
    finally:
        with session._lock:
            session._flights.pop(key, None)
            flight.set()


def bounded_map(fn, items, max_workers=3):
    if max_workers < 1:
        raise ValueError('max_workers must be positive')
    items = list(items)
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(copy_context().run, fn, item) for item in items]
        return [future.result() for future in futures]
