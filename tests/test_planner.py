import json
from types import SimpleNamespace

import httpx
import pytest

from app.planner import PlanningError, make_plan


TOOLS = [
    SimpleNamespace(name="text.echo", description="Echo text", argument_schema={"text": "string"}, active=True),
    SimpleNamespace(name="inbox.send", description="Send message", argument_schema={"message": "string"}, active=True),
]


def test_missing_model_has_actionable_error(monkeypatch):
    monkeypatch.setattr("app.planner.model_available", lambda: False)
    with pytest.raises(PlanningError, match="ollama pull"):
        make_plan("Echo something", TOOLS)


def test_ollama_timeout_is_a_planning_error(monkeypatch):
    monkeypatch.setattr("app.planner.model_available", lambda: True)
    real_client = httpx.Client

    def raise_timeout(request):
        raise httpx.ReadTimeout("model timed out")

    monkeypatch.setattr("app.planner.httpx.Client", lambda timeout: real_client(transport=httpx.MockTransport(raise_timeout)))
    with pytest.raises(PlanningError, match="timed out"):
        make_plan("Echo something", TOOLS)


def test_invalid_model_arguments_are_rejected(monkeypatch):
    monkeypatch.setattr("app.planner.model_available", lambda: True)
    real_client = httpx.Client
    output = {"summary": "Bad plan", "steps": [
        {"summary": "Send", "tool": "inbox.send", "arguments": {"url": "https://example.com"}},
    ]}

    def respond(request):
        return httpx.Response(200, json={"message": {"content": json.dumps(output)}})

    monkeypatch.setattr("app.planner.httpx.Client", lambda timeout: real_client(transport=httpx.MockTransport(respond)))
    with pytest.raises(PlanningError, match="one nonempty message argument"):
        make_plan("Send something", TOOLS)
