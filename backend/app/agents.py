"""The shopping research team. Each agent reasons only over facts it was given or fetched."""

import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from langchain.chat_models import init_chat_model
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field

from app import web
from app.reuse import brand_matches, reusable_specs, reusable_reviews
from app.config import settings
from app.constraints import constrain_requirements
from app.schemas import Criterion, Needs, Requirements
from app.stores import short_name
from app.evidence import Evidence, Verification, capture_evidence, normalize, product_identity, resolve_product_ids, valid_evidence
from app.runtime import SourceText, source_time, measure, current_session
from app.followup import BudgetExhausted, current_budget, model_budget, charge_model_call, model_timeout, model_retries

if TYPE_CHECKING:
    from app.tools import Call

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


@dataclass(frozen=True)
class Event:
    """A step of a streamed reply that isn't text, sent to the reader as its own SSE event (`status`, `sources`,
    `activity`)."""
    name: str
    data: dict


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


# --- Requirement agent: runs during planning, so the operator confirms the requirements with the plan ---

GUIDES = 2  # buying guides read per run


class Criteria(BaseModel):
    criteria: list[Criterion]


class GuideChoice(BaseModel):
    name: str
    evidence_id: int


class GuideChoices(BaseModel):
    criteria: list[GuideChoice]


def guide_evidence(guides: dict[str, str]) -> dict[int, tuple[str, str]]:
    evidence = {}
    for url, text in guides.items():
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            if len(sentence.strip()) >= 12:
                evidence[len(evidence) + 1] = (url, sentence.strip())
    return evidence


def selected_criteria(choices: list[GuideChoice], evidence: dict[int, tuple[str, str]], needs: Requirements) -> list[Criterion]:
    found = []
    guides = {}
    for url, text in evidence.values():
        guides[url] = guides.get(url, "") + " " + text
    for c in choices:
        if c.evidence_id not in evidence or re.search(r"\b(?:price|budget|cost|ratings?)\b", c.name, re.I):
            continue
        url, quote = evidence[c.evidence_id]
        terms = re.findall(r"[a-z]{3,}", c.name.lower())
        if not terms or not any(re.search(rf"\b{re.escape(term)}\b", quote, re.I) for term in terms):
            continue
        found.append(Criterion(name=c.name, why="Compare this feature using verified product evidence.",
                               target=quote, evidence_quote=quote, source_url=url))
    return list({c.name.casefold(): c for c in grounded_criteria(found, guides, needs)}.values())[:6]


def extract_requirements(goal: str) -> Requirements:
    """Reads the request, then fetches buying guides for that kind of product and turns them into criteria.
    If the web is unreachable the team still runs, without criteria, and the operator sees why."""
    needs = constrain_requirements(goal, Requirements(**ask_llm(Needs, prompt("requirements"), f"Request:\n{goal}").model_dump()))
    if not needs.category:
        return Requirements(**needs.model_dump())
    try:
        guides = buying_guides(needs)
        if not guides:
            raise RuntimeError("no buying guide could be read")
        evidence = guide_evidence(guides)
        at = datetime.now(timezone.utc)
        found = ask_llm(GuideChoices, prompt("criteria"), f"Shopper needs:\n{needs.model_dump_json()}\n\n"
                        + "\n".join(f"Evidence {number}: {text}" for number, (_, text) in evidence.items())).criteria
        # The model selects source IDs; the application copies their text and URL.
        # It never asks a small model to reconstruct citations or numeric guide targets.
        criteria = selected_criteria(found, evidence, needs)
        criteria = [c.model_copy(update={"evidence": capture_evidence(
            "requirements", c.evidence_quote, c.source_url, c.evidence_quote, guides[c.source_url],
            source_time(guides[c.source_url], at))}) for c in criteria]
        return needs.model_copy(update={"criteria": criteria,
                                       "criteria_error": None if criteria else "the guides gave no usable criteria"})
    except Exception as exc:
        return needs.model_copy(update={"criteria_error": f"{type(exc).__name__}: {exc}"[:300]})


def grounded_criteria(found: list[Criterion], guides: dict[str, str], needs: Requirements) -> list[Criterion]:
    """Accept a guide target only with a verbatim quote containing that target.

    Explicit physical specifications take precedence; other guide advice remains advisory.
    The quote preserves the model/context instead of attributing an example to another model.
    """
    normalize = lambda text: " ".join(text.casefold().split())
    result = []
    units = r"(?:w|watts?|gb|tb|mah|hz|kg|hours?|litres?|liters?)"
    for c in found:
        quote = normalize(c.evidence_quote)
        if (c.source_url not in guides or len(quote) < 12 or quote not in normalize(guides[c.source_url])
                or not c.target.strip() or normalize(c.target) not in quote):
            continue
        unit = re.search(rf"\d+(?:\.\d+)?\s*({units})\b", c.target, re.I)
        explicit = None
        if unit:
            for requirement in needs.must_haves:
                explicit = re.search(rf"\d+(?:\.\d+)?\s*{re.escape(unit[1])}\b", requirement, re.I)
                if explicit:
                    break
        result.append(c.model_copy(update={"target": explicit[0] if explicit else c.evidence_quote,
                                            "advisory": not bool(explicit),
                                            "why": "Compare this feature using verified product evidence."}))
    return result


def buying_guides(needs: Needs) -> dict[str, str]:
    """{url: text} of the first GUIDES search results that could be read."""
    query = f"how to choose {needs.category}" + (f" for {' and '.join(needs.uses)}" if needs.uses else "") + " buying guide"
    guides = {}
    for result in web.search(query, n=8):
        if not web.relevant_result(result, needs.category):
            continue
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


def product_ids(call: "Call") -> dict[str, str]:
    return resolve_product_ids(shortlist(call), call.input.get("agent.price", {}).get("prices", []))


def read_page(url: str, focus: list[str], limit: int = 3000) -> str:
    try:
        return web.page_text(url, limit=limit, focus=focus)
    except Exception:  # a page that blocks us leaves the other sources
        return ""


def search_snippets(query: str, n: int = 4, subject: str = "") -> dict[str, str]:
    """{url: "title: snippet"} of the top results, or nothing if the search fails."""
    try:
        relevant = [r for r in web.search(query, n=max(n, 8)) if web.relevant_result(r, subject or query)]
        return {r["url"]: SourceText(f"{r['title']}: {r['snippet']}", source_time(r), "snippet") for r in relevant[:n]}
    except Exception:
        return {}


def sources_text(sources: dict[str, str]) -> str:
    return "\n\n".join(f"Source {url}:\n{text}" for url, text in sources.items())


def source_subject(product: dict, call: "Call") -> str:
    # A brand/series can name different products (e.g. a mixer and a stove).
    return f"{short_name(product['name'])} {(call.requirements or {}).get('category', '')}".strip()


# --- agent.specs: each candidate's value for every criterion ---

class SpecsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FoundSpec(BaseModel):
    criterion: str
    value: str  # "unknown" when no source gives it
    source_url: str
    evidence_quote: str = ""


class Spec(FoundSpec):
    evidence: list[Evidence] = Field(default_factory=list)
    status: Literal["supported", "unknown", "conflicting"] = "unknown"


class FoundSpecs(BaseModel):
    specs: list[FoundSpec]


class ProductSpecs(BaseModel):
    name: str
    product_id: str = ""
    specs: list[Spec]  # one per criterion, in the requirements' order


class SpecsResult(BaseModel):
    reused_specs: int = 0
    products: list[ProductSpecs]
    followups: list["FollowupResult"] = Field(default_factory=list)


class FollowupResult(BaseModel):
    product_id: str
    criterion: str
    status: Literal["resolved", "conflicting", "unknown", "failed", "budget_exhausted"]
    reason: str = ""
    searches: int = 0
    model_calls: int = 0
    elapsed_seconds: float = 0


SpecsResult.model_rebuild()


def supported_spec(spec: FoundSpec, sources: dict[str, str]) -> Spec | None:
    spec = Spec.model_validate(spec.model_dump())
    if spec.source_url not in sources or not spec.value.strip(" .") or spec.value.strip().lower() == "unknown":
        return None
    normalize = lambda text: " ".join(text.casefold().strip(" .").split())
    source = sources[spec.source_url]
    evidence = spec.evidence_quote or spec.value
    if normalize(evidence) not in normalize(source) or normalize(spec.value) not in normalize(evidence):
        return None
    if re.search(r"battery|endurance|playtime|playback", spec.criterion, re.I):
        # Hours gained from a short charge aren't hours from a full battery. Inspect
        # the matching source sentence even if the model dropped the charging qualifier.
        sentences = re.split(r"[.!?\n;]+", source)
        matching = [s.strip() for s in sentences if normalize(spec.value) in normalize(s)]
        full = [s for s in matching if not re.search(
            r"(?:quick|fast|rapid)[ -]?charg|\d+\s*[- ]?min(?:ute)?s?\b|(?:from|after|with)\s+(?:a\s+)?charge", s, re.I)]
        if not full:
            return None
        # Keep ANC/usage conditions in the evidence that downstream comparisons see.
        return spec.model_copy(update={"value": full[0][:250], "evidence_quote": full[0]})
    return spec.model_copy(update={"evidence_quote": evidence})


def specs(args: SpecsArgs, call: "Call") -> SpecsResult:
    wanted = [c["name"] for c in (call.requirements or {}).get("criteria", [])] or ["Main specifications"]
    products = []
    identities = product_ids(call)
    original_sources = {}
    reused_count = 0
    for product in shortlist(call):
        identity = identities[product["name"]]
        reused = reusable_specs(call.input, identity, wanted)
        remaining = [name for name in wanted if name not in reused]
        reused_count += len(reused)
        if not remaining:
            original_sources[product['name']] = {}
            products.append(ProductSpecs(name=product['name'], product_id=identity,
                                         specs=[Spec.model_validate(reused[n]) for n in wanted]))
            continue
        focus = [w for name in remaining for w in re.findall(r'[A-Za-z]{3,}', name)]
        page = read_page(product['url'], focus)
        sources = {product["url"]: SourceText(f"Store listing: {product['name']}\n{page}", source_time(page))}
        sources |= {url: text for url, text in search_snippets(f"{short_name(product['name'])} specifications",
                                                            subject=source_subject(product, call)).items()
                    if url not in sources}
        original_sources[product["name"]] = sources
        extracted = {s.criterion.casefold(): s for s in extract_specs(product["name"], identity, remaining, sources)}
        products.append(ProductSpecs(name=product["name"], product_id=identity,
                                     specs=[Spec.model_validate(reused[n]) if n in reused else extracted[n.casefold()]
                                            for n in wanted]))
    # Facts belong to a configuration, not a retailer. Preserve conflicting values.
    for identity in {p.product_id for p in products}:
        group = [p for p in products if p.product_id == identity]
        shared = [merge_specs(name, [s for p in group for s in p.specs if s.criterion.casefold() == name.casefold()])
                  for name in wanted]
        for p in group:
            p.specs = shared
    followups = refine_specs(products, call, original_sources)
    return SpecsResult(products=products, followups=followups, reused_specs=reused_count)


def extract_specs(name: str, identity: str, wanted: list[str], sources: dict[str, str]) -> list[Spec]:
    found = ask_llm(FoundSpecs, prompt("specs"), f"Product:\n{name}\n\nCriteria:\n"
                    + "\n".join(f"- {n}" for n in wanted) + f"\n\n{sources_text(sources)}").specs
    at = datetime.now(timezone.utc)
    cited: dict[str, list[Spec]] = {}
    for s in found:
        supported = supported_spec(s, sources)
        if supported is None:
            continue
        source = sources[supported.source_url]
        record = capture_evidence(identity, supported.value, supported.source_url, supported.evidence_quote,
                                  source, source_time(source, at), getattr(source, "source_kind", "page"))
        if record:
            cited.setdefault(s.criterion.casefold(), []).append(supported.model_copy(
                update={"evidence": [record], "status": "supported"}))
    return [merge_specs(n, cited.get(n.casefold(), [])) for n in wanted]


def refine_specs(products: list[ProductSpecs], call: "Call", original_sources: dict) -> list[FollowupResult]:
    if current_session() is None:
        return []  # additional research requires an invocation scope with shared limits
    budget = current_budget()
    requirements = {c["name"].casefold(): c for c in (call.requirements or {}).get("criteria", [])}
    pending, seen = [], set()
    for product in products:
        for spec in product.specs:
            key = (product.product_id, spec.criterion.casefold())
            if spec.status in {"unknown", "conflicting"} and key not in seen:
                seen.add(key)
                priority = 0 if requirements.get(key[1], {}).get("advisory") is False else 1
                pending.append((priority, product, spec))
    reports = []
    for _, product, spec in sorted(pending, key=lambda item: item[0]):
        started = time.monotonic()
        before = (budget.searches, budget.model_calls)
        status, reason = "unknown", "No usable additional evidence"
        try:
            budget.search()
            with measure("followup"):
                query = f"{short_name(product.name)} {spec.criterion} official manufacturer specifications"
                results = web.search(query, n=5)
                hits = [r for r in results if web.relevant_result(r, source_subject({"name": product.name}, call))]
                hits.sort(key=lambda r: not bool(re.search(r"official|manufacturer|support|specifications", r.get("title", ""), re.I)))
                sources = dict(original_sources[product.name])
                if hits:
                    budget.check()
                    hit = hits[0]
                    text = read_page(hit["url"], re.findall(r"[A-Za-z]{3,}", spec.criterion), limit=4000)
                    if text:
                        sources[hit["url"]] = text
                        budget.check()
                        # The real model charges every invoke, including a schema repair.
                        with model_budget(budget):
                            additional = extract_specs(product.name, product.product_id, [spec.criterion], sources)[0]
                        merged = merge_specs(spec.criterion, [spec, additional])
                        for alias in products:
                            if alias.product_id == product.product_id:
                                alias.specs = [merged if s.criterion.casefold() == spec.criterion.casefold() else s for s in alias.specs]
                        status = "resolved" if merged.status == "supported" else merged.status
                        reason = "" if status == "resolved" else "Sources still disagree" if status == "conflicting" else "No usable additional evidence"
        except BudgetExhausted as exc:
            status, reason = "budget_exhausted", str(exc)
        except Exception as exc:
            status, reason = "failed", f"{type(exc).__name__}: {exc}"[:200]
        reports.append(FollowupResult(product_id=product.product_id, criterion=spec.criterion, status=status,
            reason=reason, searches=budget.searches - before[0], model_calls=budget.model_calls - before[1],
            elapsed_seconds=time.monotonic() - started))
        if status == "budget_exhausted":
            break
    return reports


def merge_specs(criterion: str, specs: list[Spec]) -> Spec:
    records = {e.id: e for s in specs for e in s.evidence}
    known = [s for s in specs if s.status == "supported"]
    values = {normalize(s.value).strip(" .") for s in known}
    conflict = any(s.status == "conflicting" for s in specs) or len(values) > 1
    if conflict:
        return Spec(criterion=criterion, value="unknown", source_url="", evidence=list(records.values()), status="conflicting")
    if known:
        return known[0].model_copy(update={"evidence": list(records.values())})
    return Spec(criterion=criterion, value="unknown", source_url="")


# --- agent.review: what owners and reviewers say about each candidate ---

REVIEW_FOCUS = ["Customers say", "reviews", "pros", "cons", "verdict"]


class ReviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FoundPoint(BaseModel):
    point: str
    source_url: str
    evidence_quote: str = ""


class Point(FoundPoint):
    evidence: Evidence | None = None


class FoundReview(BaseModel):
    pros: list[FoundPoint]
    cons: list[FoundPoint]


class ProductReview(BaseModel):
    name: str
    product_id: str = ""
    rating: float | None  # the store's, from agent.research
    rating_count: int | None
    pros: list[Point]
    cons: list[Point]


class ReviewResult(BaseModel):
    reused_reviews: int = 0
    products: list[ProductReview]


def mentions_reviews(text: str) -> bool:
    return any(re.search(rf"\b{re.escape(word)}\b", text, re.I) for word in REVIEW_FOCUS)


def review(args: ReviewArgs, call: "Call") -> ReviewResult:
    products = []
    reused_count = 0
    identities = product_ids(call)
    for product in shortlist(call):
        identity = identities[product["name"]]
        reused = reusable_reviews(call.input, identity)
        if reused['pros'] or reused['cons']:
            reused_count += len(reused['pros']) + len(reused['cons'])
            products.append(ProductReview(name=product['name'], product_id=identity,
                rating=product.get('rating'), rating_count=product.get('rating_count'), **reused))
            continue
        sources = {}
        if mentions_reviews(page := read_page(product["url"], REVIEW_FOCUS)):  # Flipkart's page has no reviews
            sources[product["url"]] = page
        found = search_snippets(f"{short_name(product['name'])} review", n=5, subject=source_subject(product, call))
        pages = set(sources)
        # The top two results in full, not just their snippets: review articles, or a store's own review pages.
        for url in [url for url in found if url not in sources][:2]:
            if mentions_reviews(text := read_page(url, focus=[], limit=2000)):
                found[url] = text
                pages.add(url)
        sources |= {url: text for url, text in found.items() if url not in sources}
        at = datetime.now(timezone.utc)
        said = (ask_llm(FoundReview, prompt("review"), f"Product:\n{product['name']}\n\n{sources_text(sources)}")
                if sources else FoundReview(pros=[], cons=[]))
        def supported_points(points: list[FoundPoint]) -> list[Point]:
            result = []
            for point in points:
                quote = point.evidence_quote or point.point
                e = capture_evidence(identity, point.point, point.source_url, quote,
                                     sources.get(point.source_url, ""), source_time(sources.get(point.source_url), at),
                                     "page" if point.source_url in pages else "snippet")
                if e:
                    result.append(Point(point=point.point, source_url=point.source_url, evidence_quote=quote, evidence=e))
            return result[:5]
        products.append(ProductReview(name=product["name"], product_id=identity, rating=product.get("rating"),
                                      rating_count=product.get("rating_count"),
                                      pros=supported_points(said.pros), cons=supported_points(said.cons)))
    return ReviewResult(products=products, reused_reviews=reused_count)


# --- what the team found, product by product, for the critic and the decision agent ---

def offers(call: "Call") -> list[dict]:
    """Each candidate's best known offer: the price agent's cheapest, else the one research found."""
    cheapest = {p["name"]: p["cheapest"] for p in call.input.get("agent.price", {}).get("prices", [])}
    return [cheapest.get(product["name"], product) for product in shortlist(call)]


def commercial_claim(text: str) -> bool:
    return bool(re.search(r"₹|\b(?:inr|rupees?|rs\.?|price|costs?|budget|afford\w*|ratings?|rated)\b", text, re.I))


def budget_issues(call: "Call") -> list["Issue"]:
    budget = (call.requirements or {}).get("budget_inr")
    return [Issue(product=p["name"], severity="high",
                  issue=f"Its cheapest offer, ₹{o['price_inr']:,.0f}, is over the budget of ₹{budget:,.0f}")
            for p, o in zip(shortlist(call), offers(call)) if budget is not None and o["price_inr"] > budget]


def requirements_text(call: "Call") -> str:
    req = call.requirements or {}
    lines = [f"Looking for: {req.get('category') or 'unknown'}",
             f"Budget: ₹{req['budget_inr']:,.0f}" if req.get("budget_inr") else "Budget: none given",
             f"Uses: {', '.join(req.get('uses') or []) or 'none given'}",
             f"Must have: {', '.join(req.get('must_haves') or []) or 'nothing stated'}"]
    lines += [f"Priorities: {', '.join(req.get('priorities') or []) or 'none given'}",
              f"Preferred brands (advisory): {', '.join(req.get('preferred_brands') or []) or 'none given'}",
              f"Excluded brands: {', '.join(req.get('excluded_brands') or []) or 'none given'}"]
    return "\n".join(lines + [f"Criterion {c['name']}: {c['target']}"
                             + (" (advisory guide context, not a mandatory minimum)" if c.get("advisory", True) else " (shopper requirement)")
                             for c in req.get("criteria", [])])


def dossier(call: "Call") -> str:
    specs = {p["name"]: p["specs"] for p in call.input.get("agent.specs", {}).get("products", [])}
    reviews = {p["name"]: p for p in call.input.get("agent.review", {}).get("products", [])}
    blocks = []
    for number, (product, offer) in enumerate(zip(shortlist(call), offers(call)), 1):
        name = product["name"]
        lines = [f"Product {number}: {name}", f"Cheapest offer: ₹{offer['price_inr']:,.0f} on {offer['store']}",
                 f"Store rating: {product.get('rating') or 'none'} from {product.get('rating_count') or 0} ratings"]
        lines += [f"{s['criterion']}: {s['value']}" for s in specs.get(name, []) if not commercial_claim(s['criterion'])]
        review = reviews.get(name, {})
        lines += [f"Pro: {p['point']}" for p in review.get("pros", [])] + [f"Con: {p['point']}" for p in review.get("cons", [])]
        if name in reviews and not review.get("pros") and not review.get("cons"):
            lines.append("Reviews: none found")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def by_name(text: str, products: list[dict]) -> str:
    """"Product 2" -> the second product's short name. The LLM sees numbered products, and a small model keeps
    using the numbers in its text even when told not to; the reader never sees them."""
    def name(match: re.Match) -> str:
        number = int(match[1])
        return short_name(products[number - 1]["name"]) if 1 <= number <= len(products) else match[0]
    return re.sub(r"\bProduct (\d+)\b", name, text)


# --- agent.critic: what's wrong with each candidate ---

Severity = Literal["high", "medium", "low"]


class CriticArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FoundIssue(BaseModel):
    product: int  # its number on the shortlist
    severity: Severity
    issue: str


class FoundIssues(BaseModel):
    issues: list[FoundIssue]


class Issue(BaseModel):
    product: str
    severity: Severity
    issue: str


class CriticResult(BaseModel):
    issues: list[Issue]


def quantity(text: str) -> tuple[float, str] | None:
    matches = re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(watts?|w|hours?|hrs?|h|gb|tb|kg|grams?|g|mah|hz)\b", text, re.I)
    if len(matches) != 1:
        return None  # compound values/model numbers need evidence, not guessed arithmetic
    value, unit = matches[0]
    unit = unit.lower()
    unit = {"watt": "w", "watts": "w", "hour": "h", "hours": "h", "hr": "h", "hrs": "h",
            "gram": "g", "grams": "g"}.get(unit, unit)
    return float(value), unit


def criterion_checks(call: "Call") -> tuple[list[Issue], dict[str, set[str]]]:
    """One arithmetic/unknown verdict reused by critic and decision for each candidate."""
    specs = {p["name"]: {s["criterion"].casefold(): s["value"] for s in p["specs"]}
             for p in call.input.get("agent.specs", {}).get("products", [])}
    issues, checked = [], {}
    for product in shortlist(call):
        name = product["name"]
        checked[name] = set()
        for c in (call.requirements or {}).get("criteria", []):
            if commercial_claim(c["name"]):
                continue  # current offers and store ratings are the authoritative commercial facts
            value = specs.get(name, {}).get(c["name"].casefold(), "unknown")
            target = c.get("target", "")
            actual, wanted = quantity(value), quantity(target)
            if value.strip().casefold() == "unknown":
                issues.append(Issue(product=name, severity="medium", issue=f"{c['name']}: unknown; verify before buying"))
            elif actual and wanted and actual[1] == wanted[1]:
                upper = bool(re.search(r"at most|maximum|no more than|under|below|up to", target, re.I))
                failed = actual[0] > wanted[0] if upper else actual[0] < wanted[0]
                if failed:
                    advisory = c.get("advisory", False)
                    issues.append(Issue(product=name, severity="low" if advisory else "high",
                                        issue=f"{c['name']}: {value}, {'above' if upper else 'below'} the "
                                              f"{'guide advice' if advisory else 'required target'} {target}"))
                checked[name].add(actual[1])
            else:
                continue
            checked[name].update(re.findall(r"[a-z]{3,}", c["name"].lower()))
    return issues, checked


def critic(args: CriticArgs, call: "Call") -> CriticResult:
    products = shortlist(call)
    budget = (call.requirements or {}).get("budget_inr")
    # Fixed budget and criterion checks precede qualitative review concerns.
    issues = budget_issues(call)
    verified, checked = criterion_checks(call)
    issues += verified
    found = ask_llm(FoundIssues, prompt("critic"),
                    f"Shopper's requirements:\n{requirements_text(call)}\n\n{dossier(call)}").issues
    for i in found:
        if not 1 <= i.product <= len(products) or commercial_claim(i.issue):
            continue
        name = products[i.product - 1]["name"]
        words = set(re.findall(r"[a-z]+", i.issue.lower()))
        units = {quantity(i.issue)[1]} if quantity(i.issue) else {
            quantity(m[0])[1] for m in re.finditer(r"\d+\s*(?:w|watts?|h|hours?|gb|tb|kg|mah|hz)\b", i.issue, re.I)}
        if (words | units) & checked[name]:
            continue  # the same known/unknown or numeric property already has a fixed verdict
        issues.append(Issue(product=name, severity=i.severity, issue=by_name(i.issue, products)))
    return CriticResult(issues=list({(i.product, i.issue): i for i in issues}.values()))  # once each


# --- agent.decision: the pick, and why ---

class DecisionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FoundChoice(BaseModel):
    product: int  # its number on the shortlist
    why: str


class FoundDecision(BaseModel):
    pick: FoundChoice
    runners_up: list[FoundChoice]
    caveats: list[str]


class Choice(BaseModel):
    name: str
    price_inr: float
    store: str
    url: str
    why: str
    product_id: str = ""
    evidence: list[Evidence] = Field(default_factory=list)
    observed_at: datetime | None = None


class DecisionResult(BaseModel):
    pick: Choice
    runners_up: list[Choice]
    caveats: list[str]
    issues: list[Issue]  # the critic's, so the report has them
    verification: Verification = Field(default_factory=Verification)


def decision(args: DecisionArgs, call: "Call") -> DecisionResult:
    products, best = shortlist(call), offers(call)
    identities = product_ids(call)
    issues = [Issue.model_validate(i) for i in call.input.get("agent.critic", {}).get("issues", []) if not commercial_claim(i["issue"])]
    issues += budget_issues(call)
    verified, _ = criterion_checks(call)
    issues = list({(i.product, i.issue): i for i in issues + verified}.values())
    from app.constraints import model_matches
    models = (call.requirements or {}).get("requested_models", [])
    mismatched = {p["name"] for p, offer in zip(products, best) if models and not any(
        model_matches(p["name"], m) and model_matches(offer["name"], m) for m in models)}
    issues += [Issue(product=name, severity="high", issue="Does not match the requested model/configuration")
               for name in sorted(mismatched)]
    numbers = {product["name"]: number for number, product in enumerate(products, 1)}
    found = ask_llm(FoundDecision, prompt("decision"),
                    f"Shopper's requirements:\n{requirements_text(call)}\n\n{dossier(call)}\n\nThe critic's issues:\n"
                    + ("\n".join(f"Product {numbers[i.product]} ({i.severity}): {i.issue}" for i in issues) or "none"))
    if not 1 <= found.pick.product <= len(products):
        # The retry loop asks again; a pick that isn't on the shortlist is never reported.
        raise ValueError(f"The pick, product {found.pick.product}, is not on the shortlist of {len(products)}")
    excluded_brands = (call.requirements or {}).get('excluded_brands', [])
    excluded = {p['name'] for p, offer in zip(products, best)
                if brand_matches(p['name'], excluded_brands) or brand_matches(offer['name'], excluded_brands)}
    issues += [Issue(product=name, severity='high', issue='Matches an excluded brand') for name in sorted(excluded)]
    failed = {i.product for i in verified if i.severity == "high"} | mismatched | excluded
    budget = (call.requirements or {}).get("budget_inr")
    eligible = [n for n, p in enumerate(products, 1) if p["name"] not in failed
                and (budget is None or best[n - 1]["price_inr"] <= budget)]
    if not eligible:
        raise ValueError("No candidate meets the verified numeric shopper requirements and budget; no recommendation can be made")
    if found.pick.product not in eligible:
        found.pick = FoundChoice(product=min(eligible, key=lambda n: best[n - 1]["price_inr"]), why="")

    def choice(c: FoundChoice) -> Choice:
        offer = best[c.product - 1]
        name = products[c.product - 1]["name"]
        identity = identities[name]
        facts = next((p["specs"] for p in call.input.get("agent.specs", {}).get("products", []) if p["name"] == name), [])
        evidence = [Evidence.model_validate(e) for s in facts
                    for e in s.get("evidence", []) if valid_evidence(
                        e, identity, s["value"] if s.get("status") == "supported" else None)]
        known = [f"{s['criterion']}: {s['value']}" for s in facts
                 if s.get("status") == "supported" and any(valid_evidence(e, identity, s["value"]) for e in s.get("evidence", []))
                 and s["value"].strip().lower() != "unknown" and not commercial_claim(s['criterion'])]
        for s in facts:
            if s.get("status") == "conflicting" or (s["value"].strip().lower() != "unknown" and
                    not any(valid_evidence(e, identity, s["value"]) for e in s.get("evidence", []))):
                issues.append(Issue(product=name, severity="medium",
                                    issue=f"{s['criterion']}: conflicting or missing saved evidence; verify before buying"))
        for review in call.input.get("agent.review", {}).get("products", []):
            if review["name"] == name:
                for point in review.get("pros", []) + review.get("cons", []):
                    if point.get("evidence") and valid_evidence(point["evidence"], identity, point["point"]):
                        evidence.append(Evidence.model_validate(point["evidence"]))
                    else:
                        issues.append(Issue(product=name, severity="medium", issue="Review claim lacks saved evidence; verify before buying"))
        concerns = [i for i in issues if i.product == name]
        reason = "Provisional choice; unresolved concerns remain." if concerns else "Option based on the available product evidence."
        if known:
            reason += " " + "; ".join(known[:4]) + "."
        reason += f" Listed offer: ₹{offer['price_inr']:,.0f} on {offer['store']}."
        if budget is not None:
            reason += f" Within your ₹{budget:,.0f} budget."
        product = products[c.product - 1]
        rating, count = product.get("rating"), product.get("rating_count")
        reason += (f" Store rating: {rating:g}/5" + (f" from {count:,} ratings." if count else "; rating count unavailable.")
                   if rating is not None else " No verified store rating.")
        return Choice(name=products[c.product - 1]["name"], price_inr=offer["price_inr"], store=offer["store"],
                      url=offer["url"], why=reason, product_id=identity, evidence=evidence,
                      observed_at=offer.get("observed_at"))

    runners_up = [c for c in found.runners_up if c.product in eligible and c.product != found.pick.product]
    pick = choice(found.pick)
    alternatives = [choice(c) for c in runners_up[:2]]
    warnings = [i.issue for i in issues if i.product in {c.name for c in [pick] + alternatives}]
    for c in [pick] + alternatives:
        if not c.evidence:
            warnings.append(f"{c.name}: no saved claim evidence; verify before buying")
        if c.observed_at is None:
            warnings.append(f"{c.name}: offer retrieval time unavailable; verify the current price")
    return DecisionResult(pick=pick, runners_up=alternatives,
                          caveats=list(dict.fromkeys(warnings)), issues=issues,
                          verification=Verification(status="needs_review" if warnings else "checked",
                              checks=["shortlist", "budget", "requested_model", "excluded_brands", "numeric_constraints", "saved_evidence"],
                              warnings=list(dict.fromkeys(warnings))))
