from dataclasses import replace

from app.graph import validate
from app.tools import TOOLS
from app.schemas import Plan

SEARCH = {"tool": "stores.search", "args": {"product": "Sony WH-1000XM5"}}
COMPARE = {"tool": "offers.compare", "args": {"product": "Sony WH-1000XM5"}}
EMAIL = {"tool": "notify.email", "args": {"subject": "Deals"}}


def plan(*steps, summary="Test plan"):
    """Each step depends on the one before it unless it says otherwise."""
    return Plan.model_validate({"summary": summary, "steps": [
        {"id": f"s{i}", "purpose": "A step", "depends_on": [f"s{i - 1}"] if i > 1 else [], **step}
        for i, step in enumerate(steps, 1)
    ]})


def test_valid_plan_has_no_errors():
    assert validate(plan(SEARCH, COMPARE, EMAIL)) == []


def test_empty_plan_explains_why():
    assert validate(plan(summary="No tool can book flights")) == [
        "The goal can't be done with the available tools: No tool can book flights"
    ]


def test_approval_tool_must_be_the_final_step():
    assert "step s3: notify.email needs approval, so it can only be the final step" in validate(
        plan(SEARCH, COMPARE, EMAIL, {**EMAIL, "depends_on": ["s2"]}))


def test_step_must_depend_on_the_tool_it_reads():
    assert validate(plan(SEARCH, {**COMPARE, "depends_on": []})) == [
        "step s2: offers.compare reads the stores.search result, so it must depend on that step"
    ]
    assert validate(plan(SEARCH, EMAIL)) == [
        "step s2: notify.email reads the offers.compare result, so it must depend on that step"
    ]


def test_bad_args_are_reported():
    [error] = validate(plan({"tool": "stores.search", "args": {"product": "x", "stores": ["croma"]}}))
    assert error.startswith("step s1: bad args for stores.search")


def test_step_may_read_a_tool_through_another_step():
    tools = {**TOOLS, "notify.email": replace(TOOLS["notify.email"], input_from=("stores.search", "offers.compare"))}
    assert validate(plan(SEARCH, COMPARE, EMAIL), tools) == []  # email depends on s2 only, which depends on s1
    assert validate(plan(SEARCH, COMPARE, {**EMAIL, "depends_on": []}), tools) == [
        "step s3: notify.email reads the stores.search result, so it must depend on that step",
        "step s3: notify.email reads the offers.compare result, so it must depend on that step",
    ]
