import httpx
import pytest

from app import agents, web
from app.schemas import Criterion, Needs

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
