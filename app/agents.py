"""The shopping research team. Each agent reasons only over facts it was given or fetched."""

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from langchain.chat_models import init_chat_model
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict

from app import web
from app.config import settings
from app.schemas import Criterion, Needs, Requirements
from app.stores import short_name

if TYPE_CHECKING:
    from app.tools import Call

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def ask_llm(schema: type[BaseModel], system: str, human: str):
    """One structured LLM call. reasoning=False turns thinking off and num_ctx/client_kwargs bound memory and time
    (ChatOllama options). With thinking off, Ollama doesn't enforce the json_schema format, so the schema is also in
    the instructions, and a reply that doesn't fit it is shown back to the model with the error, once."""
    llm = (init_chat_model(settings.llm_model, temperature=0, reasoning=False, num_ctx=8192,
                           client_kwargs={"timeout": 300})
           .with_structured_output(schema, method="json_schema"))
    messages = [SystemMessage(f"{system}\n\nThe reply's JSON schema:\n{json.dumps(schema.model_json_schema())}"),
                HumanMessage(human)]
    try:
        return llm.invoke(messages)
    except OutputParserException as exc:
        return llm.invoke(messages + [AIMessage(exc.llm_output or ""), HumanMessage(
            f"That reply doesn't fit the JSON schema: {str(exc).splitlines()[0][:400]}\n"
            "Reply again with only the JSON object, exactly in the schema's shape.")])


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


# --- shared by the step agents: what they read about each candidate ---

def shortlist(call: "Call") -> list[dict]:
    return call.input["agent.research"]["candidates"]


def read_page(url: str, focus: list[str], limit: int = 3000) -> str:
    try:
        return web.page_text(url, limit=limit, focus=focus)
    except Exception:  # a page that blocks us leaves the other sources
        return ""


def search_snippets(query: str, n: int = 4) -> dict[str, str]:
    """{url: "title: snippet"} of the top results, or nothing if the search fails."""
    try:
        return {r["url"]: f"{r['title']}: {r['snippet']}" for r in web.search(query, n=n)}
    except Exception:
        return {}


def sources_text(sources: dict[str, str]) -> str:
    return "\n\n".join(f"Source {url}:\n{text}" for url, text in sources.items())


# --- agent.specs: each candidate's value for every criterion ---

class SpecsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Spec(BaseModel):
    criterion: str
    value: str  # "unknown" when no source gives it
    source_url: str


class FoundSpecs(BaseModel):
    specs: list[Spec]


class ProductSpecs(BaseModel):
    name: str
    specs: list[Spec]  # one per criterion, in the requirements' order


class SpecsResult(BaseModel):
    products: list[ProductSpecs]


def specs(args: SpecsArgs, call: "Call") -> SpecsResult:
    wanted = [c["name"] for c in (call.requirements or {}).get("criteria", [])] or ["Main specifications"]
    focus = [w for name in wanted for w in re.findall(r"[A-Za-z]{3,}", name)]
    products = []
    for product in shortlist(call):
        sources = {product["url"]: f"Store listing: {product['name']}\n{read_page(product['url'], focus)}"}
        sources |= {url: text for url, text in search_snippets(f"{short_name(product['name'])} specifications").items()
                    if url not in sources}
        found = ask_llm(FoundSpecs, prompt("specs"), f"Product:\n{product['name']}\n\nCriteria:\n"
                        + "\n".join(f"- {name}" for name in wanted) + f"\n\n{sources_text(sources)}").specs
        # Only values that cite one of the sources above; anything else the model made up.
        cited = {s.criterion.lower(): s for s in found if s.source_url in sources and s.value.strip().lower() != "unknown"}
        products.append(ProductSpecs(name=product["name"], specs=[
            cited.get(name.lower()) or Spec(criterion=name, value="unknown", source_url="") for name in wanted]))
    return SpecsResult(products=products)


# --- agent.review: what owners and reviewers say about each candidate ---

REVIEW_FOCUS = ["Customers say", "reviews", "pros", "cons", "verdict"]


class ReviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Point(BaseModel):
    point: str
    source_url: str


class FoundReview(BaseModel):
    pros: list[Point]
    cons: list[Point]


class ProductReview(BaseModel):
    name: str
    rating: float | None  # the store's, from agent.research
    rating_count: int | None
    pros: list[Point]
    cons: list[Point]


class ReviewResult(BaseModel):
    products: list[ProductReview]


def mentions_reviews(text: str) -> bool:
    return any(re.search(rf"\b{re.escape(word)}\b", text, re.I) for word in REVIEW_FOCUS)


def review(args: ReviewArgs, call: "Call") -> ReviewResult:
    products = []
    for product in shortlist(call):
        sources = {}
        if mentions_reviews(page := read_page(product["url"], REVIEW_FOCUS)):  # Flipkart's page has no reviews
            sources[product["url"]] = page
        found = search_snippets(f"{short_name(product['name'])} review", n=5)
        # The top two results in full, not just their snippets: review articles, or a store's own review pages.
        for url in [url for url in found if url not in sources][:2]:
            if mentions_reviews(text := read_page(url, focus=[], limit=2000)):
                found[url] = text
        sources |= {url: text for url, text in found.items() if url not in sources}
        said = (ask_llm(FoundReview, prompt("review"), f"Product:\n{product['name']}\n\n{sources_text(sources)}")
                if sources else FoundReview(pros=[], cons=[]))
        products.append(ProductReview(name=product["name"], rating=product.get("rating"),
                                      rating_count=product.get("rating_count"),
                                      pros=[p for p in said.pros if p.source_url in sources][:5],
                                      cons=[p for p in said.cons if p.source_url in sources][:5]))
    return ReviewResult(products=products)
