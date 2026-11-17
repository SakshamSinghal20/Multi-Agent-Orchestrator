"""Shared scheduling budget for targeted research, including model repair calls."""

import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


class BudgetExhausted(RuntimeError):
    pass


@dataclass
class Budget:
    max_searches: int = 2
    max_model_calls: int = 2
    seconds: float = 60
    searches: int = 0
    model_calls: int = 0
    started: float | None = None

    def check(self):
        if self.started is None:
            self.started = time.monotonic()
        if time.monotonic() - self.started >= self.seconds:
            raise BudgetExhausted("Follow-up scheduling deadline reached")

    def search(self):
        self.check()
        if self.searches >= self.max_searches:
            raise BudgetExhausted("Follow-up search limit reached")
        self.searches += 1

    def model(self):
        self.check()
        if self.model_calls >= self.max_model_calls:
            raise BudgetExhausted("Follow-up model-call limit reached")
        self.model_calls += 1


_budget = ContextVar("followup_budget", default=None)
_active = ContextVar("active_followup", default=None)


@contextmanager
def followup_scope():
    token = _budget.set(Budget())
    try:
        yield
    finally:
        _budget.reset(token)


def current_budget():
    return _budget.get() or Budget()


@contextmanager
def model_budget(budget):
    budget.model()  # reserve before calling any adapter, even one that makes no repair calls
    token = _active.set([budget, True])
    try:
        yield
    finally:
        _active.reset(token)


def charge_model_call():
    if active := _active.get():
        if active[1]:
            active[1] = False
        else:
            active[0].model()


def model_timeout(default=300):
    if active := _active.get():
        budget = active[0]
        budget.check()
        return max(0.1, min(default, budget.seconds - (time.monotonic() - budget.started)))
    return default


def model_retries(default=6):
    """Client-side retries multiply the request timeout, so a follow-up call gets one attempt within its deadline."""
    return 0 if _active.get() else default
