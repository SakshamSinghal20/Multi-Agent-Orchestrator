import uuid

import httpx
import pytest

from app import agents, llm, stores, tools, web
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
        assert params["safesearch"] == 2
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
    def ask_llm(schema, system, human):
        return LAPTOP if schema is Needs else agents.GuideChoices(criteria=[
            agents.GuideChoice(name="RAM", evidence_id=1), agents.GuideChoice(name="Made up", evidence_id=999)])

    monkeypatch.setattr(agents, "ask_llm", ask_llm)
    monkeypatch.setattr(web, "search", lambda query, n: [
        {"url": "https://short.example", "title": "Laptop guide", "snippet": ""},
        {"url": GUIDE, "title": "Laptop buying guide", "snippet": ""}])
    monkeypatch.setattr(web, "page_text", lambda url: "Choose 16 GB RAM for programming and gaming. " * (25 if url == GUIDE else 1))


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


def test_literal_budget_overrides_a_model_that_invents_a_lakh(monkeypatch):
    monkeypatch.setattr(agents, "ask_llm", lambda *a: LAPTOP)
    monkeypatch.setattr(web, "search", lambda query, n: [])
    requirements = agents.extract_requirements("Find a gaming laptop under INR 1 in India. Do not email.")
    assert requirements.budget_inr == 1


def test_buying_guides_skip_unrelated_search_results_before_fetching(monkeypatch):
    unrelated = "https://unrelated.example/"
    monkeypatch.setattr(web, "search", lambda query, n: [
        {"url": unrelated, "title": "Unrelated entertainment homepage", "snippet": "Welcome"},
        {"url": GUIDE, "title": "How to choose a laptop", "snippet": "Laptop buying guide"},
    ])
    fetched = []
    def page(url):
        fetched.append(url)
        return "Laptop buying advice " * 50
    monkeypatch.setattr(web, "page_text", page)
    assert list(agents.buying_guides(LAPTOP)) == [GUIDE]
    assert fetched == [GUIDE]


def test_source_relevance_uses_the_category_and_exact_model():
    mixer = {"title": "Butterfly Rapid 750W mixer grinder review", "snippet": ""}
    stove = {"title": "Butterfly Rapid two burner gas stove review", "snippet": ""}
    assert web.relevant_result(mixer, "Butterfly Rapid mixer grinder")
    assert not web.relevant_result(stove, "Butterfly Rapid mixer grinder")
    assert not web.relevant_result({"title": "Sony WH-1000XM4 headphones review", "snippet": ""},
                                   "Sony WH-1000XM5 headphones")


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


def test_a_redirect_to_a_private_address_is_refused(monkeypatch):
    def handler(request):
        if request.url.host == "8.8.8.8":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8000/api/v1/runs"})
        return httpx.Response(200, text="<p>" + "secret " * 100 + "</p>")

    real = httpx.Client
    monkeypatch.setattr(stores.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    with pytest.raises(ValueError, match="refused to fetch http://127.0.0.1:8000"):
        stores.fetch_http("http://8.8.8.8/", allowed=web.is_public)


def test_fetch_refuses_huge_slow_and_non_text_bodies(monkeypatch):
    def handler(request):
        if request.url.path == "/huge":
            return httpx.Response(200, headers={"content-type": "text/html"}, content=iter([b"x" * 1_000_000] * 6))
        if request.url.path == "/slow":
            return httpx.Response(200, headers={"content-type": "text/html"}, content=iter([b"a", b"b"]))
        if request.url.path == "/video":
            return httpx.Response(200, headers={"content-type": "video/mp4"}, content=b"\0" * 10)
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content="<p>café</p>".encode())

    real = httpx.Client
    monkeypatch.setattr(stores.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert stores.fetch_http("http://example.com/ok") == "<p>café</p>"
    with pytest.raises(ValueError, match="over 5000000 bytes"):
        stores.fetch_http("http://example.com/huge")
    with pytest.raises(ValueError, match="not a text page"):
        stores.fetch_http("http://example.com/video")
    monkeypatch.setattr(stores, "FETCH_SECONDS", -1)
    with pytest.raises(ValueError, match="took over"):
        stores.fetch_http("http://example.com/slow")


def test_excerpt_keeps_the_text_around_the_focus_words():
    text = "Menu " * 300 + "Processor: Intel Core i5-13420H. " + "Offer " * 300 + "Memory: 16 GB. Programmers love it."
    found = web.excerpt(text, ["Processor", "RAM", "Memory"], limit=2000)
    assert "Intel Core i5-13420H" in found and "16 GB" in found and " … " in found
    assert "Programmers" in found  # in the window after "Memory", not a match for "RAM" inside "Programmers"
    assert web.excerpt("no focus words here", ["Processor"], limit=7) == "no focu"


# --- agent.specs and agent.review: the LLM reads fetched sources; anything uncited is dropped ---

PAGE = "https://www.amazon.in/dp/B0DXVGVNKN"
SNIPPET = "https://reviews.example/acer-alg"


@pytest.fixture
def web_for_one_product(monkeypatch):
    monkeypatch.setattr(web, "page_text", lambda url, limit, focus: "About this item Processor : Intel Core i5-13420H. "
                                                        "Customers say it is good value")
    monkeypatch.setattr(web, "search", lambda query, n: [{"url": SNIPPET, "title": "Acer ALG review", "snippet": "Runs hot"}])
    product = {"name": "Acer ALG, Intel Core i5-13420H, 16GB RAM", "url": PAGE, "store": "amazon", "price_inr": 90_400,
               "rating": 4.0, "rating_count": 371}
    return call(input={"agent.research": {"candidates": [product]}}, requirements={"criteria": [
        {"name": "Processor"}, {"name": "Memory (RAM)"}, {"name": "Display"}]})


def test_specs_keep_cited_values_and_say_unknown_for_the_rest(monkeypatch, web_for_one_product):
    def ask_llm(schema, system, human):
        assert f"Source {PAGE}:\nStore listing: Acer ALG" in human and f"Source {SNIPPET}:" in human
        return agents.FoundSpecs(specs=[
            agents.Spec(criterion="processor", value="Intel Core i5-13420H", source_url=PAGE),
            agents.Spec(criterion="Memory (RAM)", value="32 GB", source_url="https://invented.example"),
            agents.Spec(criterion="Display", value="unknown", source_url="")])

    monkeypatch.setattr(agents, "ask_llm", ask_llm)
    [product] = agents.specs(agents.SpecsArgs(), web_for_one_product).products
    assert [(s.criterion, s.value, s.source_url) for s in product.specs] == [
        ("processor", "Intel Core i5-13420H", PAGE), ("Memory (RAM)", "unknown", ""), ("Display", "unknown", "")]


def test_review_keeps_cited_points_and_the_store_rating(monkeypatch, web_for_one_product):
    monkeypatch.setattr(agents, "ask_llm", lambda schema, system, human: agents.FoundReview(
        pros=[agents.Point(point="Good value", source_url=PAGE)],
        cons=[agents.Point(point="Runs hot", source_url=SNIPPET), agents.Point(point="Made up", source_url="https://x.example")]))
    [product] = agents.review(agents.ReviewArgs(), web_for_one_product).products
    assert (product.rating, product.rating_count) == (4.0, 371)
    # The retrieved review page replaces its snippet and does not support "Runs hot".
    assert [p.point for p in product.pros] == ["Good value"] and product.cons == []


def test_review_and_specs_exclude_unrelated_snippets_and_fetches(monkeypatch, web_for_one_product):
    bad = "https://unrelated.example/"
    wrong_model = "https://reviews.example/acer-other"
    monkeypatch.setattr(web, "search", lambda query, n: [
        {"url": bad, "title": "Entertainment homepage", "snippet": "Unrelated material"},
        {"url": wrong_model, "title": "Acer XYZ review", "snippet": "Another model"},
        {"url": SNIPPET, "title": "Acer ALG review and specifications", "snippet": "Runs hot"}])
    fetched = []
    def page(url, limit, focus):
        fetched.append(url)
        return "Acer ALG reviews: Customers say it is good value"
    monkeypatch.setattr(web, "page_text", page)
    def ask(schema, system, human):
        assert bad not in human and wrong_model not in human and SNIPPET in human
        return schema(specs=[]) if schema is agents.FoundSpecs else schema(pros=[], cons=[])
    monkeypatch.setattr(agents, "ask_llm", ask)
    agents.specs(agents.SpecsArgs(), web_for_one_product)
    agents.review(agents.ReviewArgs(), web_for_one_product)
    assert bad not in fetched and wrong_model not in fetched and SNIPPET in fetched


def test_ask_llm_shows_a_reply_that_misses_the_schema_back_to_the_model(monkeypatch):
    from langchain_core.exceptions import OutputParserException
    asked = []

    class Model:
        def with_structured_output(self, schema, method):
            return self

        def invoke(self, messages):
            asked.append(messages)
            if len(asked) == 1:
                raise OutputParserException("pros.0 Input should be a valid dictionary", llm_output='{"pros": ["Fast"]}')
            return agents.FoundReview(pros=[], cons=[])

    monkeypatch.setattr(llm, "init_chat_model", lambda *a, **kw: Model())
    assert agents.ask_llm(agents.FoundReview, "Review it.", "Product: X") == agents.FoundReview(pros=[], cons=[])
    first, second = asked
    assert '"source_url"' in first[0].content  # the schema is in the instructions
    assert second[2].content == '{"pros": ["Fast"]}' and "pros.0 Input should be a valid dictionary" in second[3].content


# --- agent.critic and agent.decision ---

def team_call(**kw):
    products = [{"name": "Acer Nitro V", "store": "amazon", "price_inr": 72_000, "url": "https://a/1"},
                {"name": "HP Victus", "store": "flipkart", "price_inr": 98_000, "url": "https://f/2"}]
    prices = {"prices": [{"name": "Acer Nitro V", "cheapest": products[0]},
                         {"name": "HP Victus", "cheapest": {**products[1], "price_inr": 104_000, "store": "vijaysales"}}]}
    return call(input={"agent.research": {"candidates": products}, "agent.price": prices, **kw},
                requirements={"budget_inr": 100_000, "criteria": [{"name": "GPU", "target": "RTX 4050"}]})


def test_critic_checks_the_budget_itself_and_keeps_only_listed_products(monkeypatch):
    def ask_llm(schema, system, human):
        assert "Product 2: HP Victus\nCheapest offer: ₹1,04,000" not in human  # rupees, not Indian grouping
        assert "Product 2: HP Victus\nCheapest offer: ₹104,000 on vijaysales" in human and "Criterion GPU: RTX 4050" in human
        return agents.FoundIssues(issues=[agents.FoundIssue(product=1, severity="medium", issue="GPU: RTX 3050"),
                                          agents.FoundIssue(product=3, severity="high", issue="not listed")])

    monkeypatch.setattr(agents, "ask_llm", ask_llm)
    assert [(i.product, i.severity) for i in agents.critic(agents.CriticArgs(), team_call()).issues] == [
        ("HP Victus", "high"), ("Acer Nitro V", "medium"), ("HP Victus", "medium")]


def test_decision_must_pick_from_the_shortlist(monkeypatch):
    pick = agents.FoundChoice(product=3, why="?")
    monkeypatch.setattr(agents, "ask_llm", lambda schema, system, human: agents.FoundDecision(
        pick=pick, runners_up=[], caveats=[]))
    with pytest.raises(ValueError, match="not on the shortlist"):
        agents.decision(agents.DecisionArgs(), team_call())
    pick = agents.FoundChoice(product=2, why="Product 2 has a faster GPU than Product 1; Product 7 doesn't exist")
    result = agents.decision(agents.DecisionArgs(), team_call())
    assert (result.pick.name, result.pick.price_inr, result.pick.store) == ("Acer Nitro V", 72_000, "amazon")
    assert "faster GPU" not in result.pick.why
    assert "GPU: unknown" in result.caveats[0]
