import uuid
from pathlib import Path

import httpx
import pytest

from app import stores
from app.tools import Call, CompareArgs, compare_offers

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("name", list(stores.STORES))
def test_each_parser_reads_its_saved_search_page(name):
    """The fixtures are real search pages for 'sony wh-1000xm5' (trimmed). A failure here after a refresh = the
    store changed its markup."""
    offers = stores.STORES[name].parse((FIXTURES / f"{name}.html").read_text())
    assert offers
    for offer in offers:
        assert offer["name"] and offer["url"].startswith("https://")
        assert 1_000 < offer["price_inr"] < 200_000


def test_flipkart_list_layout_reads_names_from_the_item_list():
    """Phones are listed in a different layout (no title attribute): names come from the page's ItemList."""
    offers = stores.parse_flipkart((FIXTURES / "flipkart_list.html").read_text())
    assert [(o["name"], o["price_inr"]) for o in offers[:2]] == [
        ("Apple iPhone 16 (Black, 128 GB)", 69_900), ("Apple iPhone 16 (White, 128 GB)", 69_900),
    ]


def test_blocked_http_falls_back_to_the_browser(monkeypatch):
    def blocked(url):
        raise httpx.HTTPStatusError("403", request=httpx.Request("GET", url), response=httpx.Response(403))

    monkeypatch.setattr(stores, "fetch_http", blocked)
    monkeypatch.setattr(stores, "fetch_browser", lambda url: (FIXTURES / "amazon.html").read_text())
    offers = stores.search_store("amazon", "Sony WH-1000XM5")
    assert offers and all(offer["store"] == "amazon" for offer in offers)


def test_compare_keeps_the_product_ranks_and_flags_budget():
    def offer(name, price, url):
        return {"store": "amazon", "name": name, "price_inr": price, "url": url}

    found = [
        offer("Sony WH-1000XM5 Headphones, Black", 29_990, "https://a/1"),
        offer("Sony WH1000XM5 Silver", 27_500, "https://a/2"),
        offer("Sony WH-1000XM5 Headphones, Black", 28_990, "https://a/1"),  # same URL, cheaper: kept
        offer("Sony WF-1000XM5 earbuds", 14_999, "https://a/3"),            # other model
        offer("Case for Sony WH-1000XM5", 999, "https://a/4"),              # accessory, far under the median
        offer("Sony WH-1000XM5 Blue", 31_990, "https://a/5"),
    ]
    result = compare_offers(CompareArgs(product="Sony WH-1000XM5", max_price=29_000, top=2),
                            Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(), input={"stores.search": {"offers": found}}))
    assert [(o.url, o.price_inr, o.under_max_price) for o in result.offers] == [
        ("https://a/2", 27_500, True), ("https://a/1", 28_990, True),
    ]
    assert result.dropped == 3


def test_compare_matches_whole_model_names():
    found = [{"store": "flipkart", "name": name, "price_inr": price, "url": f"https://f/{i}"}
             for i, (name, price) in enumerate([("Apple iPhone 16e (Black, 128 GB)", 59_900),
                                                ("Apple iPhone 16 (Black, 128 GB)", 69_900),
                                                ("Apple iPhone 16 (Black, 256 GB)", 79_900)])]
    result = compare_offers(CompareArgs(product="iPhone 16 128GB"),
                            Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(), input={"stores.search": {"offers": found}}))
    assert [o.name for o in result.offers] == ["Apple iPhone 16 (Black, 128 GB)"]
