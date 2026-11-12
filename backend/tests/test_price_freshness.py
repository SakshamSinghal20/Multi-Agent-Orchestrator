import uuid
from datetime import datetime, timezone

from app import tools


def test_price_refresh_replaces_old_observation_of_same_listing(monkeypatch):
    old = tools.Offer(name="Device X1 16 GB", store="amazon", price_inr=1000,
                      url="https://shop.example/x1", observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    fresh = old.model_copy(update={"price_inr": 1200, "observed_at": datetime(2026, 11, 12, tzinfo=timezone.utc)})
    monkeypatch.setattr(tools, "search_stores", lambda *a: tools.SearchResult(product="Device X1", offers=[fresh], failed=[]))
    call = tools.Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(), input={"agent.research": {
        "query": "Device X1", "stores": ["amazon"], "budget_inr": 1000, "candidates": [old.model_dump()], "failed": [], "dropped": 0}})
    result = tools.price(tools.PriceArgs(), call).prices[0]
    assert result.cheapest.price_inr == 1200
    assert result.cheapest.observed_at == fresh.observed_at
