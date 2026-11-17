"""The model chain: handing over to the next model, and reporting a rate limit."""
import pytest
from langchain_core.messages import AIMessage

from app import llm
from app.assistant import chats


def test_stream_chain_hands_over_only_before_the_first_token(monkeypatch):
    from dataclasses import replace
    behaviour = {}

    class Model:
        def __init__(self, name):
            self.name = name
        def stream(self, messages):
            for item in behaviour[self.name]:
                if isinstance(item, Exception):
                    raise item
                yield AIMessage(item)
    monkeypatch.setattr(llm, "settings", replace(llm.settings, llm_model="groq:a", llm_fallbacks=("groq:b",)))
    monkeypatch.setattr(llm, "chat_model", lambda name, last: Model(name))
    behaviour.update({"groq:a": [RuntimeError("429")], "groq:b": ["fine", ""]})
    assert list(llm.stream_chain([])) == [("groq:b", "fine")]
    behaviour.update({"groq:a": ["half", RuntimeError("dropped")]})
    with pytest.raises(RuntimeError, match="dropped"):
        list(llm.stream_chain([]))

    class Limited(Exception):  # what the Groq and OpenAI clients raise for HTTP 429
        status_code = 429
        response = type("Response", (), {"status_code": 429, "headers": {"retry-after": "7"}})()
    behaviour.update({"groq:a": [Limited("slow down")], "groq:b": [ConnectionError("down")]})
    with pytest.raises(llm.RateLimited) as caught:
        list(llm.stream_chain([]))
    assert caught.value.seconds == 7 and "rate-limited" in chats.failure_text(caught.value)
