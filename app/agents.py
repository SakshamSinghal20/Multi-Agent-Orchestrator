"""The shopping research team. Each agent reasons only over facts it was given or fetched."""

from pathlib import Path

from langchain.chat_models import init_chat_model
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from app import web
from app.config import settings
from app.schemas import Criterion, Needs, Requirements

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def ask_llm(schema: type[BaseModel], system: str, human: str):
    """One structured LLM call. json_schema makes the provider constrain the output to `schema`.
    reasoning=False turns thinking off and num_ctx/client_kwargs bound memory and time (ChatOllama options)."""
    llm = init_chat_model(settings.llm_model, temperature=0, reasoning=False,
                          num_ctx=8192, client_kwargs={"timeout": 300})
    # A small local model now and then answers with something that doesn't parse (e.g. `null`); ask once more.
    return (llm.with_structured_output(schema, method="json_schema")
            .with_retry(retry_if_exception_type=(OutputParserException,), stop_after_attempt=2)
            .invoke([SystemMessage(system), HumanMessage(human)]))


# --- Requirement agent: runs during planning, so the operator confirms the requirements with the plan ---

GUIDES = 2  # buying guides read per run


class Criteria(BaseModel):
    criteria: list[Criterion]


def extract_requirements(goal: str) -> Requirements:
    """Reads the request, then fetches buying guides for that kind of product and turns them into criteria.
    If the web is unreachable the team still runs, without criteria, and the operator sees why."""
    needs = ask_llm(Needs, prompt("requirements"), f"Request:\n{goal}")
    if not needs.category:
        return Requirements(**needs.model_dump())
    try:
        guides = buying_guides(needs)
        if not guides:
            raise RuntimeError("no buying guide could be read")
        found = ask_llm(Criteria, prompt("criteria"), f"Shopper needs:\n{needs.model_dump_json()}\n\n"
                        + "\n\n".join(f"Guide {url}:\n{text}" for url, text in guides.items())).criteria
        # Only criteria that cite one of the guides; anything else the model made up.
        criteria = [c for c in found if c.source_url in guides]
        return Requirements(**needs.model_dump(), criteria=criteria,
                            criteria_error=None if criteria else "the guides gave no usable criteria")
    except Exception as exc:
        return Requirements(**needs.model_dump(), criteria_error=f"{type(exc).__name__}: {exc}"[:300])


def buying_guides(needs: Needs) -> dict[str, str]:
    """{url: text} of the first GUIDES search results that could be read."""
    query = f"how to choose {needs.category}" + (f" for {' and '.join(needs.uses)}" if needs.uses else "") + " buying guide"
    guides = {}
    for result in web.search(query, n=8):
        if len(guides) == GUIDES:
            break
        try:
            text = web.page_text(result["url"])
        except Exception:  # one unreadable page doesn't matter; the next result is tried
            continue
        if len(text) >= 500:
            guides[result["url"]] = text
    return guides
