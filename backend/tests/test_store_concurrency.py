import threading
import uuid

from app import stores, tools
from app.runtime import research_session


def test_stores_overlap_keep_order_and_reuse_original_price_time(monkeypatch):
    barrier = threading.Barrier(2)
    calls = []
    def fetch(store, product):
        calls.append(store)
        if store == "reliancedigital":
            raise RuntimeError("Fixture store unavailable")
        if len([s for s in calls if s != "reliancedigital"]) <= 2:
            barrier.wait(timeout=5)  # a serial implementation cannot satisfy this
        return [{"store": store, "name": "Device X1", "price_inr": 1000, "url": f"https://{store}.example/x1"}]
    monkeypatch.setattr(stores, "search_store", fetch)
    args = tools.SearchArgs(product="Device X1", stores=["amazon", "flipkart", "reliancedigital"])
    call = tools.Call(run_id=uuid.uuid4(), step_id=uuid.uuid4())
    with research_session(str(call.run_id)) as session:
        first = tools.search_stores(args, call)
        second = tools.search_stores(args, call)
    assert [o.store for o in first.offers] == ["amazon", "flipkart"]
    assert [o.observed_at for o in first.offers] == [o.observed_at for o in second.offers]
    assert calls.count("amazon") == 1 and calls.count("flipkart") == 1
    assert calls.count("reliancedigital") == 2  # failures are retried, not cached
    assert first.failed[0].store == "reliancedigital"
    assert session.snapshot()["cache"]["hits"] == 2


def test_fixture_experiment_reduces_duplicate_fetches_from_four_to_two(monkeypatch):
    calls = []
    def fetch(store, product):
        calls.append((store, product))
        return [{"store": store, "name": product, "price_inr": 1000, "url": f"https://{store}.example/x1"}]
    monkeypatch.setattr(stores, "search_store", fetch)
    args = tools.SearchArgs(product="Device X1", stores=["amazon", "flipkart"])
    call = tools.Call(run_id=uuid.uuid4(), step_id=uuid.uuid4())
    tools.search_stores(args, call)
    tools.search_stores(args, call)
    assert len(calls) == 4
    calls.clear()
    with research_session(str(call.run_id)):
        tools.search_stores(args, call)
        tools.search_stores(args, call)
    assert len(calls) == 2
