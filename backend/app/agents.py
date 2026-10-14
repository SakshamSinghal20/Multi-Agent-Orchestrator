"""The shopping research team. Each agent reasons only over facts it was given or fetched."""

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from langchain.chat_models import init_chat_model
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict

from app import web
from app.config import settings
from app.constraints import constrain_requirements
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
        found = ask_llm(GuideChoices, prompt("criteria"), f"Shopper needs:\n{needs.model_dump_json()}\n\n"
                        + "\n".join(f"Evidence {number}: {text}" for number, (_, text) in evidence.items())).criteria
        # The model selects source IDs; the application copies their text and URL.
        # It never asks a small model to reconstruct citations or numeric guide targets.
        criteria = selected_criteria(found, evidence, needs)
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


def read_page(url: str, focus: list[str], limit: int = 3000) -> str:
    try:
        return web.page_text(url, limit=limit, focus=focus)
    except Exception:  # a page that blocks us leaves the other sources
        return ""


def search_snippets(query: str, n: int = 4, subject: str = "") -> dict[str, str]:
    """{url: "title: snippet"} of the top results, or nothing if the search fails."""
    try:
        relevant = [r for r in web.search(query, n=max(n, 8)) if web.relevant_result(r, subject or query)]
        return {r["url"]: f"{r['title']}: {r['snippet']}" for r in relevant[:n]}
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


class Spec(BaseModel):
    criterion: str
    value: str  # "unknown" when no source gives it
    source_url: str
    evidence_quote: str = ""


class FoundSpecs(BaseModel):
    specs: list[Spec]


class ProductSpecs(BaseModel):
    name: str
    specs: list[Spec]  # one per criterion, in the requirements' order


class SpecsResult(BaseModel):
    products: list[ProductSpecs]


def supported_spec(spec: Spec, sources: dict[str, str]) -> Spec | None:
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
    focus = [w for name in wanted for w in re.findall(r"[A-Za-z]{3,}", name)]
    products = []
    for product in shortlist(call):
        sources = {product["url"]: f"Store listing: {product['name']}\n{read_page(product['url'], focus)}"}
        sources |= {url: text for url, text in search_snippets(f"{short_name(product['name'])} specifications",
                                                            subject=source_subject(product, call)).items()
                    if url not in sources}
        found = ask_llm(FoundSpecs, prompt("specs"), f"Product:\n{product['name']}\n\nCriteria:\n"
                        + "\n".join(f"- {name}" for name in wanted) + f"\n\n{sources_text(sources)}").specs
        # Only values that cite one of the sources above; anything else the model made up.
        cited = {s.criterion.lower(): supported for s in found if (supported := supported_spec(s, sources)) is not None}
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
        found = search_snippets(f"{short_name(product['name'])} review", n=5, subject=source_subject(product, call))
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


# --- what the team found, product by product, for the critic and the decision agent ---

def offers(call: "Call") -> list[dict]:
    """Each candidate's best known offer: the price agent's cheapest, else the one research found."""
    cheapest = {p["name"]: p["cheapest"] for p in call.input.get("agent.price", {}).get("prices", [])}
    return [cheapest.get(product["name"], product) for product in shortlist(call)]


def requirements_text(call: "Call") -> str:
    req = call.requirements or {}
    lines = [f"Looking for: {req.get('category') or 'unknown'}",
             f"Budget: ₹{req['budget_inr']:,.0f}" if req.get("budget_inr") else "Budget: none given",
             f"Uses: {', '.join(req.get('uses') or []) or 'none given'}",
             f"Must have: {', '.join(req.get('must_haves') or []) or 'nothing stated'}"]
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
        lines += [f"{s['criterion']}: {s['value']}" for s in specs.get(name, [])]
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


def critic(args: CriticArgs, call: "Call") -> CriticResult:
    products = shortlist(call)
    budget = (call.requirements or {}).get("budget_inr")
    # The one fixed check: the shopper's own budget. Everything else is judged against the fetched criteria.
    issues = [Issue(product=product["name"], severity="high",
                    issue=f"Its cheapest offer, ₹{offer['price_inr']:,.0f}, is over the budget of ₹{budget:,.0f}")
              for product, offer in zip(products, offers(call)) if budget and offer["price_inr"] > budget]
    found = ask_llm(FoundIssues, prompt("critic"),
                    f"Shopper's requirements:\n{requirements_text(call)}\n\n{dossier(call)}").issues
    issues += [Issue(product=products[i.product - 1]["name"], severity=i.severity, issue=by_name(i.issue, products))
               for i in found if 1 <= i.product <= len(products)]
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


class DecisionResult(BaseModel):
    pick: Choice
    runners_up: list[Choice]
    caveats: list[str]
    issues: list[Issue]  # the critic's, so the report has them


def decision(args: DecisionArgs, call: "Call") -> DecisionResult:
    products, best = shortlist(call), offers(call)
    issues = [Issue.model_validate(i) for i in call.input.get("agent.critic", {}).get("issues", [])]
    numbers = {product["name"]: number for number, product in enumerate(products, 1)}
    found = ask_llm(FoundDecision, prompt("decision"),
                    f"Shopper's requirements:\n{requirements_text(call)}\n\n{dossier(call)}\n\nThe critic's issues:\n"
                    + ("\n".join(f"Product {numbers[i.product]} ({i.severity}): {i.issue}" for i in issues) or "none"))
    if not 1 <= found.pick.product <= len(products):
        # The retry loop asks again; a pick that isn't on the shortlist is never reported.
        raise ValueError(f"The pick, product {found.pick.product}, is not on the shortlist of {len(products)}")

    def choice(c: FoundChoice) -> Choice:
        offer = best[c.product - 1]
        return Choice(name=products[c.product - 1]["name"], price_inr=offer["price_inr"], store=offer["store"],
                      url=offer["url"], why=by_name(c.why, products))

    runners_up = [c for c in found.runners_up if 1 <= c.product <= len(products) and c.product != found.pick.product]
    return DecisionResult(pick=choice(found.pick), runners_up=[choice(c) for c in runners_up[:2]],
                          caveats=[by_name(c, products) for c in found.caveats[:5]], issues=issues)
