import uuid
from datetime import datetime, timezone

from app import agents, tools
from app.tools import Call

URL = "https://shop.example/sony"


def test_evidence_rejects_invented_quote_and_keeps_application_timestamp():
    from app.evidence import capture_evidence
    at = datetime(2026, 11, 12, tzinfo=timezone.utc)
    assert capture_evidence("p1", "30 hours", URL, "30 hours", "Only 3 hours from a quick charge.", at) is None
    e = capture_evidence("p1", "30 hours", URL, "30 hours with ANC on.", "Battery: 30 hours with ANC on.", at)
    assert e.retrieved_at == at
    assert e.product_id == "p1" and e.source_kind == "page"
    assert e.evidence_quote in e.source_text and e.id


def test_identity_normalizes_punctuation_but_preserves_configuration():
    from app.evidence import product_identity
    assert product_identity("Sony WH-1000XM5") == product_identity("sony WH1000XM5")
    assert product_identity("Laptop 16 GB 512 GB") != product_identity("Laptop 8 GB 512 GB")
    assert product_identity("Sony WH1000XM4") != product_identity("Sony WH1000XM5")


def test_quote_is_copied_from_source_instead_of_model_normalized_text():
    from app.evidence import capture_evidence
    source = "Battery endurance: Up  to 30 HOURS with ANC on."
    e = capture_evidence("p", "30 hours", URL, "up to 30 hours", source, datetime.now(timezone.utc))
    assert e.evidence_quote == "Up  to 30 HOURS"
    assert e.evidence_quote in e.source_text


def product_call(products=None):
    return Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(),
                input={"agent.research": {"candidates": products or [
                    {"name": "Sony WH-1000XM5", "url": URL, "store": "amazon", "price_inr": 27000}]}},
                requirements={"criteria": [{"name": "Battery Life", "target": "Long endurance"}]})


def test_reviews_reject_url_only_hallucinations_and_capture_quotes(monkeypatch):
    monkeypatch.setattr(agents, "read_page", lambda *a, **kw: "Customer reviews: Comfortable for long journeys.")
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {})
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundReview(
        pros=[agents.Point(point="Comfortable", source_url=URL, evidence_quote="Comfortable for long journeys.")],
        cons=[agents.Point(point="Breaks easily", source_url=URL, evidence_quote="Breaks easily")]))
    p = agents.review(agents.ReviewArgs(), product_call()).products[0]
    assert not p.cons
    assert p.pros[0].evidence.evidence_quote == "Comfortable for long journeys."
    assert p.pros[0].evidence.retrieved_at.tzinfo is not None


def test_duplicate_identity_shares_facts_and_preserves_conflicting_sources(monkeypatch):
    products = [{"name": "Sony WH-1000XM5", "url": URL, "store": "amazon", "price_inr": 27000},
                {"name": "Sony WH1000XM5", "url": "https://other.example/sony", "store": "flipkart", "price_inr": 26000}]
    monkeypatch.setattr(agents, "read_page", lambda url, *a, **kw: "Battery life: 30 hours." if url == URL else "Battery life: 40 hours.")
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {})
    answers = iter([agents.FoundSpecs(specs=[agents.Spec(criterion="Battery Life", value=value, source_url=p["url"])])
                    for p, value in zip(products, ["30 hours", "40 hours"])])
    monkeypatch.setattr(agents, "ask_llm", lambda *a: next(answers))
    result = agents.specs(agents.SpecsArgs(), product_call(products))
    for p in result.products:
        assert p.specs[0].value == "unknown"
        assert p.specs[0].status == "conflicting"
        assert len(p.specs[0].evidence) == 2
    assert result.products[0].product_id == result.products[1].product_id


def test_recommendation_does_not_present_legacy_specs_as_verified(monkeypatch):
    call = product_call()
    call.input["agent.specs"] = {"products": [{"name": "Sony WH-1000XM5", "specs": [
        {"criterion": "Battery Life", "value": "70 hours", "source_url": URL}]}]}
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundDecision(
        pick=agents.FoundChoice(product=1, why="Perfect"), runners_up=[], caveats=[]))
    result = agents.decision(agents.DecisionArgs(), call)
    assert "70 hours" not in result.pick.why
    assert result.verification.status == "needs_review"
    assert any("evidence" in c.lower() for c in result.caveats)


def test_decision_rechecks_requested_model_even_for_saved_shortlist(monkeypatch):
    call = product_call()
    call.requirements["requested_models"] = ["Sony WH1000XM4"]
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundDecision(
        pick=agents.FoundChoice(product=1, why="Perfect"), runners_up=[], caveats=[]))
    import pytest
    with pytest.raises(ValueError, match="No candidate meets"):
        agents.decision(agents.DecisionArgs(), call)


def test_confirmed_cross_store_aliases_share_facts_without_merging_unmatched_variants(monkeypatch):
    products = [{"name": "Sony WH-1000XM5 Wireless Headphones Black", "url": URL, "store": "amazon", "price_inr": 27000},
                {"name": "Sony WH1000XM5 Black Bluetooth", "url": "https://other.example/sony", "store": "flipkart", "price_inr": 26000}]
    call = product_call(products)
    call.input["agent.price"] = {"prices": [{"name": products[0]["name"], "matched_offers": products}]}
    monkeypatch.setattr(agents, "read_page", lambda url, *a, **kw: "Battery life: 30 hours." if url == URL else "No battery information")
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {})
    answers = iter([agents.FoundSpecs(specs=[agents.Spec(criterion="Battery Life", value="30 hours", source_url=URL)]),
                    agents.FoundSpecs(specs=[])])
    monkeypatch.setattr(agents, "ask_llm", lambda *a: next(answers))
    result = agents.specs(agents.SpecsArgs(), call)
    assert result.products[0].product_id == result.products[1].product_id
    assert result.products[1].specs[0].status == "supported"
    from app.evidence import resolve_product_ids
    unlinked = resolve_product_ids(products, [])
    assert unlinked[products[0]["name"]] != unlinked[products[1]["name"]]
