import uuid

import pytest

from app.constraints import constrain_requirements, model_matches
from app.schemas import Requirements
from app.tools import Call, Offer, ResearchArgs, SearchResult, research
from app import tools


@pytest.mark.parametrize("model,category", [
    ("Sony WH-1000XM5", "headphones"), ("Butterfly Rapid 750W", "mixer grinder"),
    ("ASICS Jolt 4", "running shoes"), ("Samsung Galaxy M35", "smartphone"),
    ("Apple AirPods Pro", "headphones"),
])
def test_named_model_survives_requirement_model_omission(model, category):
    req = constrain_requirements(f"Compare {model} {category} under INR 6000",
                                Requirements(category=category, budget_inr=None, uses=[], must_haves=[]))
    assert req.requested_models == [model]
    assert model in req.must_haves


def test_general_shopping_and_spaced_model_identity():
    req = constrain_requirements("Find a new gaming laptop under INR 1",
                                Requirements(category="laptop", budget_inr=None, uses=[], must_haves=[]))
    assert req.requested_models == []
    assert model_matches("Sony WH1000XM5 Bluetooth", "Sony WH-1000XM5")
    assert not model_matches("Sony WF1000XM5", "Sony WH-1000XM5")
    assert not model_matches("ASICS Jolt 5 shoes", "ASICS Jolt 4")
    assert model_matches("ASICS Mens JOLT4 running shoes", "ASICS Jolt 4")


def test_model_survives_a_more_specific_category_and_lowercase_names():
    req = Requirements(category="over-ear headphones", budget_inr=None, uses=[], must_haves=[])
    assert constrain_requirements("Compare Sony WH-1000XM5 headphones", req).requested_models == ["Sony WH-1000XM5"]
    req.requested_models = ["bose quietcomfort", "invented model"]
    actual = constrain_requirements("Find headphones from bose quietcomfort", req)
    assert actual.requested_models == ["bose quietcomfort"]


def test_research_filters_other_models_even_when_they_rate_better(monkeypatch):
    def offer(name, rating):
        return Offer(name=name, price_inr=2500, store="amazon", url="https://a/" + str(rating), rating=rating, rating_count=100)
    found = [offer("Butterfly Plus 750W", 5), offer("Butterfly Rapid 750 W", 4)]
    queries = []
    def search(args, call):
        queries.append(args.product)
        return SearchResult(product=args.product, offers=found, failed=[])
    monkeypatch.setattr(tools, "search_stores", search)
    call = Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(), requirements={"requested_models": ["Butterfly Rapid 750W"]})
    result = research(ResearchArgs(query="mixer grinder"), call)
    assert queries == ["Butterfly Rapid 750W"]
    assert [o.name for o in result.candidates] == ["Butterfly Rapid 750 W"]
    found.pop()
    with pytest.raises(RuntimeError, match="matching the requested model"):
        research(ResearchArgs(query="mixer grinder"), call)
