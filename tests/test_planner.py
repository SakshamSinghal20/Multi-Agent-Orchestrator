from app.graph import validate
from app.schemas import Plan

ECHO = {"tool": "text.echo", "args": {"text": "hello"}}
SEND = {"tool": "inbox.send", "args": {"message": "hello"}}


def plan(*steps, summary="Test plan"):
    return Plan.model_validate({"summary": summary, "steps": [
        {"id": f"s{i}", "purpose": "A step", "depends_on": [], **step} for i, step in enumerate(steps, 1)
    ]})


def test_valid_plan_has_no_errors():
    assert validate(plan(ECHO, SEND)) == []


def test_empty_plan_explains_why():
    assert validate(plan(summary="No tool can book flights")) == [
        "The goal can't be done with the available tools: No tool can book flights"
    ]


def test_approval_tool_must_be_the_final_step():
    assert validate(plan(SEND, ECHO)) == ["step s1: inbox.send needs approval, so it can only be the final step"]


def test_approval_tool_can_only_be_used_once():
    assert validate(plan(SEND, SEND)) == ["step s1: inbox.send needs approval, so it can only be the final step"]


def test_bad_args_are_reported():
    [error] = validate(plan({"tool": "inbox.send", "args": {"url": "https://example.com"}}))
    assert error.startswith("step s1: bad args for inbox.send")
