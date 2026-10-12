import uuid

import httpx
import pytest

from app import agents, tools, web
from app.schemas import Criterion, Needs
from app.tools import Call, Offer, PriceArgs, ResearchArgs, ResearchResult, SearchResult

LAPTOP = Needs(category="laptop", budget_inr=100000, uses=["programming", "gaming"], must_haves=[])
GUIDE = "https://guides.example/laptops"


def test_search_reads_searxng_json_and_asks_again_when_empty(monkeypatch):
    answers = [{"results": []}, {"results": [
        {"title": "Guide", "url": GUIDE, "content": "How to choose", "engines": ["bing"]},
        {"title": "Other", "url": "https://other.example", "engines": ["duckduckgo"]},
    ]}]
    asked = []

    def get(url, params, timeout):
        asked.append(params["q"])
        return httpx.Response(200, json=answers.pop(0), request=httpx.Request("GET", url))

    monkeypatch.setattr(web.httpx, "get", get)
    monkeypatch.setattr(web, "RETRY_SECONDS", 0)
    assert web.search("laptop guide", n=1) == [{"title": "Guide", "url": GUIDE, "snippet": "How to choose"}]
    assert asked == ["laptop guide", "laptop guide"]


def test_visible_text_drops_scripts_and_chrome():
    html = "<html><body><nav>Menu</nav><script>var x = 1;</script><p>Get   16 GB\nRAM.</p><footer>©</footer></body></html>"
    assert web.visible_text(html) == "Get 16 GB RAM."


@pytest.fixture
def fake_team(monkeypatch):
    """The LLM answers by schema; the web has one readable guide and one page too short to use."""
    criteria = [Criterion(name="RAM", why="IDEs and games both need it", target="16 GB", source_url=GUIDE),
                Criterion(name="Made up", why="no guide says this", target="?", source_url="https://invented.example")]

    def ask_llm(schema, system, human):
        return LAPTOP if schema is Needs else agents.Criteria(criteria=criteria)

    monkeypatch.setattr(agents, "ask_llm", ask_llm)
    monkeypatch.setattr(web, "search", lambda query, n: [{"url": "https://short.example"}, {"url": GUIDE}])
    monkeypatch.setattr(web, "page_text", lambda url: "x" * (1000 if url == GUIDE else 100))


def test_requirements_keep_only_criteria_that_cite_a_fetched_guide(fake_team):
    requirements = agents.extract_requirements("I need a laptop for programming + gaming under ₹1 lakh")
    assert (requirements.category, requirements.budget_inr, requirements.criteria_error) == ("laptop", 100000, None)
    assert [c.name for c in requirements.criteria] == ["RAM"]


def test_requirements_without_the_web_still_plan_and_say_why(fake_team, monkeypatch):
    def down(query, n):
        raise httpx.ConnectError("SearXNG is not running")

    monkeypatch.setattr(web, "search", down)
    requirements = agents.extract_requirements("I need a laptop for programming + gaming under ₹1 lakh")
    assert requirements.criteria == [] and "SearXNG is not running" in requirements.criteria_error


def test_non_shopping_request_searches_nothing(monkeypatch):
    monkeypatch.setattr(agents, "ask_llm", lambda schema, system, human: Needs(category="", budget_inr=None, uses=[], must_haves=[]))
    monkeypatch.setattr(web, "search", lambda query, n: pytest.fail("searched"))
    assert agents.extract_requirements("Book me a flight to Goa").criteria == []


# --- agent.research and agent.price: no LLM, only the stores ---

def offer(name, price, store="amazon", rating=None, count=None, url=None):
    return Offer(store=store, name=name, price_inr=price, url=url or f"https://{store}/{name}",
                 rating=rating, rating_count=count)


def call(**kw):
    return Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(), **kw)


def test_research_keeps_the_best_rated_within_budget(monkeypatch):
    found = [offer("Acer Nitro V 16GB 512GB", 72_000, rating=4.2, count=900),
             offer("HP Victus 16GB 512GB", 98_000, rating=4.4, count=3_000),
             offer("HP Victus 16GB 512GB", 98_000, store="flipkart", rating=4.4, count=3_000, url="https://f/1"),
             offer("HP Victus 16GB 512GB Blue", 97_000, rating=4.4, count=3_000),  # a variant sharing the reviews
             offer("Lenovo Legion 7", 250_000, rating=4.8, count=10_000),  # over budget
             offer("Laptop bag", 1_200, rating=4.5, count=50_000),         # accessory
             offer("Dell G15 16GB 512GB", 95_000)]                           # no rating: last
    monkeypatch.setattr(tools, "search_stores", lambda args, call: SearchResult(product=args.product, offers=found, failed=[]))
    result = tools.research(ResearchArgs(query="gaming laptop", stores=["amazon", "flipkart"]),
                            call(requirements={"budget_inr": 100_000}))
    assert [c.name for c in result.candidates] == ["HP Victus 16GB 512GB", "Acer Nitro V 16GB 512GB", "Dell G15 16GB 512GB"]
    assert (result.budget_inr, result.dropped, result.stores) == (100_000, 4, ["amazon", "flipkart"])


def test_research_with_nothing_affordable_fails_the_step(monkeypatch):
    found = [offer("Lenovo Legion 7", 250_000), offer("Asus ROG", 240_000)]
    monkeypatch.setattr(tools, "search_stores", lambda args, call: SearchResult(product=args.product, offers=found, failed=[]))
    with pytest.raises(RuntimeError, match="within the budget"):
        tools.research(ResearchArgs(query="gaming laptop"), call(requirements={"budget_inr": 50_000}))


def test_price_finds_the_same_product_elsewhere_or_keeps_its_own_offer(monkeypatch):
    victus = offer("HP Victus, Ryzen 7, 6GB RTX 3050, 16GB DDR5, 512GB SSD", 98_000)
    nitro = offer("Acer Nitro V (16 GB/512 GB)", 72_000)
    elsewhere = {"HP Victus": [offer("HP Victus Ryzen 7 (16 GB/512 GB SSD/6 GB Graphics)", 94_000, store="flipkart"),
                               offer("HP Victus Ryzen 5 (16 GB/512 GB SSD/6 GB Graphics)", 80_000, store="flipkart"),
                               offer("HP Victus Ryzen 5 (8 GB/512 GB SSD/6 GB Graphics)", 69_000, store="flipkart"),
                               offer("HP Victus sleeve 16GB 512GB 6GB", 900, store="flipkart")]}

    def judge(schema, system, human):
        # Code already dropped the 8 GB one and the sleeve; the LLM sees two and says only the Ryzen 7 is the same.
        assert "1. HP Victus Ryzen 7" in human and "2. HP Victus Ryzen 5 (16 GB" in human and "3." not in human
        return tools.SameListings(listings=[tools.Verdict(number=1, mismatch=""),
                                            tools.Verdict(number=2, mismatch="processor: Ryzen 5, not Ryzen 7"),
                                            tools.Verdict(number=7, mismatch="")])  # 7 doesn't exist: ignored

    def search(args, call):
        if args.product not in elsewhere:
            raise RuntimeError("No store returned results")
        return SearchResult(product=args.product, offers=elsewhere[args.product], failed=[])

    monkeypatch.setattr(tools, "search_stores", search)
    monkeypatch.setattr(agents, "ask_llm", judge)
    shortlist = ResearchResult(query="laptop", stores=["amazon", "flipkart"], budget_inr=None,
                               candidates=[victus, nitro], failed=[], dropped=0)
    result = tools.price(PriceArgs(), call(input={"agent.research": shortlist.model_dump()}))
    hp, acer = result.prices
    assert (hp.searched_for, hp.cheapest.price_inr, hp.cheapest.store, hp.offers) == ("HP Victus", 94_000, "flipkart", 2)
    assert (acer.cheapest, acer.offers, acer.failed[0].store) == (nitro, 1, "all")


def test_page_text_reads_only_public_pages():
    for url in ["http://127.0.0.1:8000/api/v1/runs", "http://localhost:8025", "file:///etc/passwd",
                "http://169.254.169.254/latest/meta-data", "http://[::1]/", "http://10.0.0.5/"]:
        with pytest.raises(ValueError, match="not a public web page"):
            web.page_text(url)
    assert web.is_public("https://8.8.8.8/")
