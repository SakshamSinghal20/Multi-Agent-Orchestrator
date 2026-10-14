from dataclasses import replace

from app.graph import constrain_plan, validate
from app.tools import TOOLS
from app.schemas import Plan, Requirements

RESEARCH = {"tool": "agent.research", "args": {"query": "gaming laptop"}}
PRICE = {"tool": "agent.price", "args": {}}
SPECS = {"tool": "agent.specs", "args": {}}
REVIEW = {"tool": "agent.review", "args": {}}
CRITIC = {"tool": "agent.critic", "args": {}}
DECISION = {"tool": "agent.decision", "args": {}}
TEAM = (RESEARCH, PRICE, SPECS, REVIEW, CRITIC, DECISION)  # chained: each step reaches all earlier ones
EMAIL = {"tool": "notify.email", "args": {"subject": "Deals"}}


def plan(*steps, summary="Test plan"):
    """Each step depends on the one before it unless it says otherwise."""
    return Plan.model_validate({"summary": summary, "steps": [
        {"id": f"s{i}", "purpose": "A step", "depends_on": [f"s{i - 1}"] if i > 1 else [], **step}
        for i, step in enumerate(steps, 1)
    ]})


def test_valid_plan_has_no_errors():
    assert validate(plan(*TEAM, EMAIL)) == []


def test_plan_prose_cannot_relax_the_budget_and_opt_out_removes_email():
    original = plan(*TEAM, EMAIL, summary="Search laptops under INR 1000 and email the result")
    original.steps[0].purpose = "Shortlist laptops under INR 1000"
    req = Requirements(category="laptop", budget_inr=1, uses=[], must_haves=[], email_allowed=False)
    saved = constrain_plan(original, req)
    assert "₹1.0" in saved.summary and "1000" not in saved.summary
    assert "₹1.0" in saved.steps[0].purpose and "1000" not in saved.steps[0].purpose
    assert saved.steps[-1].tool == "agent.decision"
    assert original.steps[-1].tool == "notify.email"  # don't mutate the model response


def test_budget_does_not_erase_an_unsupported_plan_explanation():
    req = Requirements(category="", budget_inr=3000, uses=[], must_haves=[])
    unsupported = plan(summary="No tool can book flights")
    assert constrain_plan(unsupported, req).summary == unsupported.summary


def test_empty_plan_explains_why():
    assert validate(plan(summary="No tool can book flights")) == [
        "The goal can't be done with the available tools: No tool can book flights"
    ]


def test_approval_tool_must_be_the_final_step():
    assert "step s7: notify.email needs approval, so it can only be the final step" in validate(
        plan(*TEAM, EMAIL, {**EMAIL, "depends_on": ["s6"]}))


def test_step_must_depend_on_the_tool_it_reads():
    assert validate(plan(RESEARCH, {**PRICE, "depends_on": []})) == [
        "step s2: agent.price reads the agent.research result, so it must depend on that step"
    ]
    assert validate(plan(RESEARCH, EMAIL)) == [
        "step s2: notify.email reads the agent.decision result, so it must depend on that step"
    ]
    # The critic needs price, specs and review; reaching them through each other counts.
    assert validate(plan(RESEARCH, PRICE, {**CRITIC, "depends_on": ["s2"]})) == [
        "step s3: agent.critic reads the agent.specs result, so it must depend on that step",
        "step s3: agent.critic reads the agent.review result, so it must depend on that step",
    ]


def test_bad_args_are_reported():
    [error] = validate(plan({"tool": "agent.research", "args": {"query": "laptop", "stores": ["croma"]}}))
    assert error.startswith("step s1: bad args for agent.research")


def test_step_may_read_a_tool_through_another_step():
    tools = {**TOOLS, "notify.email": replace(TOOLS["notify.email"], input_from=("agent.research", "agent.price"))}
    assert validate(plan(RESEARCH, PRICE, EMAIL), tools) == []  # email depends on s2 only, which depends on s1
    assert validate(plan(RESEARCH, PRICE, {**EMAIL, "depends_on": []}), tools) == [
        "step s3: notify.email reads the agent.research result, so it must depend on that step",
        "step s3: notify.email reads the agent.price result, so it must depend on that step",
    ]
