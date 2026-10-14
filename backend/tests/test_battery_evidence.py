import uuid

from app import agents
from app.tools import Call
import pytest

URL = "https://shop.example/wh1000xm5"


@pytest.mark.parametrize("value", ["", " ", "."])
def test_empty_values_are_not_supported_by_a_citation(value):
    assert agents.supported_spec(agents.Spec(criterion="Battery Life", value=value, source_url=URL),
                                 {URL: "Store listing. 3 hours from a 3-minute charge."}) is None


def test_quick_charge_playback_cannot_be_reported_as_full_battery_life(monkeypatch):
    product = {"name": "Sony WH1000XM5", "url": URL, "store": "amazon", "price_inr": 27490}
    call = Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(), input={"agent.research": {"candidates": [product]}},
                requirements={"criteria": [{"name": "Battery Life"}]})
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {})
    monkeypatch.setattr(agents, "read_page", lambda *a, **kw: "3 hours of use from a 3-minute charge.")
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundSpecs(specs=[
        agents.Spec(criterion="Battery Life", value="3 hours", source_url=URL)]))
    [spec] = agents.specs(agents.SpecsArgs(), call).products[0].specs
    assert spec.value == "unknown"


def test_full_endurance_is_kept_with_its_qualifiers(monkeypatch):
    product = {"name": "Sony WH1000XM5", "url": URL, "store": "amazon", "price_inr": 27490}
    call = Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(), input={"agent.research": {"candidates": [product]}},
                requirements={"criteria": [{"name": "Battery Life"}]})
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {})
    monkeypatch.setattr(agents, "read_page", lambda *a, **kw: "Battery life: 30 hours with ANC on. 3 hours from a 3-minute charge.")
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundSpecs(specs=[
        agents.Spec(criterion="Battery Life", value="30 hours with ANC on", source_url=URL)]))
    [spec] = agents.specs(agents.SpecsArgs(), call).products[0].specs
    assert "30 hours with ANC on" in spec.value and "3-minute" not in spec.value


def test_battery_value_with_only_a_valid_url_and_no_support_is_unknown(monkeypatch):
    product = {"name": "Sony WH1000XM5", "url": URL, "store": "amazon", "price_inr": 27490}
    call = Call(run_id=uuid.uuid4(), step_id=uuid.uuid4(), input={"agent.research": {"candidates": [product]}},
                requirements={"criteria": [{"name": "Battery Life"}]})
    monkeypatch.setattr(agents, "search_snippets", lambda *a, **kw: {})
    monkeypatch.setattr(agents, "read_page", lambda *a, **kw: "No endurance information.")
    monkeypatch.setattr(agents, "ask_llm", lambda *a: agents.FoundSpecs(specs=[
        agents.Spec(criterion="Battery Life", value="70 hours", source_url=URL)]))
    assert agents.specs(agents.SpecsArgs(), call).products[0].specs[0].value == "unknown"
