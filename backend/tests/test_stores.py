from pathlib import Path

import httpx
import pytest

from app import stores

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("name", list(stores.STORES))
def test_each_parser_reads_its_saved_search_page(name):
    """The fixtures are real search pages for 'sony wh-1000xm5' (trimmed). A failure here after a refresh = the
    store changed its markup."""
    offers = stores.STORES[name].parse((FIXTURES / f"{name}.html").read_text(encoding="utf-8"))
    assert offers
    for offer in offers:
        assert offer["name"] and offer["url"].startswith("https://")
        assert 1_000 < offer["price_inr"] < 200_000


def test_flipkart_list_layout_reads_names_from_the_item_list():
    """Phones are listed in a different layout (no title attribute): names come from the page's ItemList."""
    offers = stores.parse_flipkart((FIXTURES / "flipkart_list.html").read_text(encoding="utf-8"))
    assert [(o["name"], o["price_inr"]) for o in offers[:2]] == [
        ("Apple iPhone 16 (Black, 128 GB)", 69_900), ("Apple iPhone 16 (White, 128 GB)", 69_900),
    ]


@pytest.mark.parametrize("name", ["amazon", "flipkart"])
def test_amazon_and_flipkart_read_ratings(name):
    """Saved laptop searches: most cards have a rating and a count; sponsored or new ones may have neither."""
    offers = stores.STORES[name].parse((FIXTURES / f"{name}_laptop.html").read_text(encoding="utf-8"))
    rated = [o for o in offers if o.get("rating") is not None]
    assert len(rated) >= len(offers) / 2
    assert all(1 <= o["rating"] <= 5 and o["rating_count"] >= 1 for o in rated)


def test_blocked_http_falls_back_to_the_browser(monkeypatch):
    def blocked(url):
        raise httpx.HTTPStatusError("403", request=httpx.Request("GET", url), response=httpx.Response(403))

    monkeypatch.setattr(stores, "fetch_http", blocked)
    monkeypatch.setattr(stores, "fetch_browser", lambda url: (FIXTURES / "amazon.html").read_text(encoding="utf-8"))
    offers = stores.search_store("amazon", "Sony WH-1000XM5")
    assert offers and all(offer["store"] == "amazon" for offer in offers)
