"""Calling the language model: one place for every agent, the research team's and the assistant's.

The model is LLM_MODEL, with LLM_FALLBACKS tried in order when it fails (rate limit, outage, no network), so a
"model" here is really that chain. `ask_llm` makes one structured call (a Pydantic object back); `stream_chain` streams
a plain-text reply; `stream_chunks` streams one turn that may call tools. Prompts live in backend/prompts/<name>.md.
"""
import json
import logging
import threading
from pathlib import Path

from langchain.chat_models import init_chat_model
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel

from app.config import settings
from app.followup import BudgetExhausted, charge_model_call, model_retries, model_timeout
from app.runtime import measure

log = logging.getLogger(__name__)
PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
MODEL_LOCK = threading.Lock()


def prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def chat_model(name: str, last: bool):
    if name.startswith("ollama:"):
        return init_chat_model(name, temperature=0, reasoning=False, num_ctx=8192,
                               client_kwargs={"timeout": model_timeout()})
    # Hosted: an earlier model in the chain hands over at once instead of waiting out a rate limit
    # (Groq counts limits per model); the last one retries with backoff.
    return init_chat_model(name, temperature=0, timeout=model_timeout(60), max_retries=model_retries() if last else 0)


def invoke_chain(schema: type[BaseModel], messages):
    """Tries LLM_MODEL, then each LLM_FALLBACKS model, on any failure but a malformed reply (repaired by the caller)
    or a spent follow-up budget (model_timeout raises it before each attempt). Metrics record which model answered."""
    chain = (settings.llm_model, *settings.llm_fallbacks)
    for position, name in enumerate(chain):
        try:
            with measure(f"model.{name}"):
                return chat_model(name, position == len(chain) - 1).with_structured_output(
                    schema, method="json_schema").invoke(messages)
        except (OutputParserException, BudgetExhausted):
            raise
        except Exception as exc:
            if position == len(chain) - 1:
                raise
            log.warning("model %s failed (%s); trying %s", name, describe(exc), chain[position + 1])
    raise AssertionError("unreachable: the last model's failure is re-raised")


class RateLimited(Exception):
    """Every model in the chain failed and at least one only for its rate limit, which clears after `seconds`."""
    def __init__(self, seconds: float):
        super().__init__(f"rate limit reached; retry in {seconds:.0f}s")
        self.seconds = seconds


def retry_after(exc) -> float | None:
    """Seconds until a rate-limited (HTTP 429) call may be retried, or None for any other failure."""
    response = getattr(exc, "response", None)
    if getattr(exc, "status_code", None) != 429 and getattr(response, "status_code", None) != 429:
        return None
    try:
        return float(response.headers.get("retry-after", 10))
    except (AttributeError, ValueError):
        return 10.0


def describe(exc) -> str:
    return f"{type(exc).__name__}: {str(exc)[:200]}"


def stream_chunks(messages, tools=()):
    """Streams one model turn as (model, AIMessageChunk) pairs through the same chain, with `tools` bound when given.
    A model that fails before its first text or tool call hands over to the next; once output has reached the reader
    the turn can't switch models, so it raises."""
    chain = (settings.llm_model, *settings.llm_fallbacks)
    waits = []
    for position, name in enumerate(chain):
        started = False
        try:
            model = chat_model(name, position == len(chain) - 1)
            with measure(f"model.{name}"):
                for chunk in (model.bind_tools(tools) if tools else model).stream(messages):
                    started = started or bool(chunk.content or chunk.tool_call_chunks)
                    yield name, chunk
            return
        except Exception as exc:
            if started:
                raise
            if (wait := retry_after(exc)) is not None:
                waits.append(wait)
            if position == len(chain) - 1:
                if waits:
                    raise RateLimited(min(waits)) from exc
                raise
            log.warning("model %s failed (%s); trying %s", name, describe(exc), chain[position + 1])


def stream_chain(messages):
    """A plain-text reply as (model, text) pairs."""
    for name, chunk in stream_chunks(messages):
        if isinstance(chunk.content, str) and chunk.content:
            yield name, chunk.content


def ask_llm(schema: type[BaseModel], system: str, human: str):
    """One structured LLM call. reasoning=False turns thinking off and num_ctx/client_kwargs bound memory and time
    (ChatOllama options). With thinking off, Ollama doesn't enforce the json_schema format, so the schema is also in
    the instructions, and a reply that doesn't fit it is shown back to the model with the error, once."""
    messages = [SystemMessage(f"{system}\n\nThe reply's JSON schema:\n{json.dumps(schema.model_json_schema())}"),
                HumanMessage(human)]
    def invoke(messages):
        with measure("model_wait"):
            MODEL_LOCK.acquire()
        try:
            charge_model_call()
            with measure("llm"):
                return invoke_chain(schema, messages)
        finally:
            MODEL_LOCK.release()
    try:
        return invoke(messages)
    except OutputParserException as exc:
        return invoke(messages + [AIMessage(exc.llm_output or ""), HumanMessage(
            f"That reply doesn't fit the JSON schema: {str(exc).splitlines()[0][:400]}\n"
            "Reply again with only the JSON object, exactly in the schema's shape.")])
