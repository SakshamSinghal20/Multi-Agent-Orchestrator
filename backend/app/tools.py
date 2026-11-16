"""The tool catalog the planner chooses from. The pipeline knows nothing else about tools."""

import re
import smtplib
import statistics
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app import agents, stores
from app.reuse import brand_matches
from app.config import settings
from app.constraints import email_allowed
from app.db import Notification, Run, SessionLocal, Step, ToolRegistry
from app.evidence import product_identity, resolve_product_ids
from app.runtime import cached, bounded_map, measure


class NonRetryableToolError(ValueError):
    """Repeating this operation cannot safely recover it."""


class DeliveryUncertain(NonRetryableToolError, RuntimeError):
    """SMTP may have accepted the message. An operator must reconcile delivery."""


@dataclass(frozen=True)
class Call:
    """Which step is calling a tool. step_id is the idempotency key for side effects, so a retry repeats nothing.
    input is {tool: result} of every completed step upstream of this one; requirements are the plan's."""
    run_id: uuid.UUID
    step_id: uuid.UUID
    input: dict = field(default_factory=dict)
    requirements: dict | None = None


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    result_model: type[BaseModel]
    fn: Callable[[BaseModel, Call], BaseModel]
    requires_approval: bool = False  # the run pauses for the operator before this tool runs
    input_from: tuple[str, ...] = ()  # tools whose results this one needs; the step must come after them


# --- searching the stores: what the research and price agents build on ---

StoreName = Literal["amazon", "flipkart", "reliancedigital", "vijaysales"]


class Offer(BaseModel):
    store: str
    name: str
    price_inr: float = Field(gt=0, allow_inf_nan=False)
    url: str
    rating: float | None = None  # out of 5, where the store shows it
    rating_count: int | None = None
    product_id: str = ""
    observed_at: datetime | None = None

    @model_validator(mode="after")
    def identify(self):
        if not self.product_id:
            self.product_id = product_identity(self.name)
        return self


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product: str = Field(min_length=2, max_length=100, description="What to search for, e.g. 'Sony WH-1000XM5'")
    stores: list[StoreName] = Field(default=list(stores.STORES), min_length=1)


class StoreFailure(BaseModel):
    store: str
    reason: str


class SearchResult(BaseModel):
    product: str
    offers: list[Offer]
    failed: list[StoreFailure]


def search_stores(args: SearchArgs, call: Call) -> SearchResult:
    offers, failed = [], []
    def search_one(store):
        try:
            def fetch():
                with measure("store_fetch"):
                    found = stores.search_store(store, args.product)
                    at = datetime.now(timezone.utc)
                    return [{**o, "observed_at": at} for o in found]
            found = cached("listings", (store, args.product), fetch, ttl=60)
            return found, None if found else StoreFailure(store=store, reason="no results found")
        except Exception as exc:  # one store being down or blocking us doesn't stop the others
            return [], StoreFailure(store=store, reason=f"{type(exc).__name__}: {exc}"[:200])
    for found, failure in bounded_map(search_one, dict.fromkeys(args.stores), max_workers=3):
        offers.extend(found)
        if failure:
            failed.append(failure)
    if not offers:
        raise RuntimeError("No store returned results: " + "; ".join(f"{f.store}: {f.reason}" for f in failed))
    return SearchResult(product=args.product, offers=offers, failed=failed)


def words(text: str) -> set[str]:
    """Lowercase words, with "WH-1000XM5" -> "wh1000xm5" and "128 GB" -> "128gb", so names compare across stores."""
    text = re.sub(r"(?<=[a-z0-9])[-/](?=[a-z0-9])", "", text.lower())
    text = re.sub(r"(\d)\s+(gb|tb|mb|mah|w|hz|inch)\b", r"\1\2", text)
    return set(re.findall(r"[a-z0-9]+", text))


def without_accessories(offers: list[Offer]) -> list[Offer]:
    """Drops offers under half the median price: the cases, cables and spare parts listed next to a product."""
    if not offers:
        return offers
    floor = statistics.median(o.price_inr for o in offers) / 2
    return [o for o in offers if o.price_inr >= floor]


# --- agent.research: the shortlist, from the stores' own search pages ---

CANDIDATES = 5  # each LLM agent spends ~90 s per candidate on a local 9b model


class ResearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2, max_length=100,
                       description="What to type into the stores' search box: the kind of product and its main use, "
                                   "e.g. 'gaming laptop', 'mixer grinder 750W'. A brand or model only if the goal names one")
    stores: list[StoreName] = Field(default=list(stores.STORES), min_length=1,
                                    description="amazon and flipkart sell everything; reliancedigital and vijaysales "
                                                "sell only electronics and appliances")


class ResearchResult(BaseModel):
    query: str
    stores: list[str]
    budget_inr: float | None
    candidates: list[Offer]  # best rated first
    failed: list[StoreFailure]
    dropped: int  # over budget, accessories, duplicates and the rest past the shortlist


def popularity(offer: Offer) -> float:
    return (offer.rating or 0) * (offer.rating_count or 0)


def research(args: ResearchArgs, call: Call) -> ResearchResult:
    from app.constraints import model_matches
    models = (call.requirements or {}).get("requested_models", [])
    query = " or ".join(models) if models else args.query
    found = search_stores(SearchArgs(product=query, stores=args.stores), call)
    budget = (call.requirements or {}).get("budget_inr")
    excluded = (call.requirements or {}).get('excluded_brands', [])
    matching = [o for o in found.offers if not brand_matches(o.name, excluded)
                and (not models or any(model_matches(o.name, m) for m in models))]
    affordable = [o for o in without_accessories(matching) if budget is None or o.price_inr <= budget]
    candidates, seen = [], set()
    for offer in sorted(affordable, key=popularity, reverse=True):
        # The same listing twice, or variants of one listing (they share its rating and count), count once.
        keys = {frozenset(words(offer.name))} | ({(offer.store, offer.rating, offer.rating_count)} if offer.rating_count else set())
        if not keys & seen:
            candidates.append(offer)
        seen |= keys
    candidates = candidates[:CANDIDATES]
    if not candidates:
        cap = f" within the budget of ₹{budget:,.0f}" if budget is not None else ""
        identity = f" matching the requested model ({', '.join(models)})" if models else ""
        raise RuntimeError(f"None of the {len(found.offers)} products found{identity} is available{cap}")
    return ResearchResult(query=query, stores=list(dict.fromkeys(args.stores)), budget_inr=budget,
                          candidates=candidates, failed=found.failed, dropped=len(found.offers) - len(candidates))


# --- agent.price: each candidate's cheapest offer across the stores ---

class PriceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CandidatePrice(BaseModel):
    name: str  # the candidate, as agent.research found it
    searched_for: str
    cheapest: Offer
    offers: int  # offers for this product found across the stores, its own included
    failed: list[StoreFailure]
    product_id: str = ""
    matched_offers: list[Offer] = Field(default_factory=list)


class PriceResult(BaseModel):
    prices: list[CandidatePrice]  # in agent.research's order


def sizes(name: str) -> set[str]:
    return {f"{n}{unit.lower()}" for n, unit in re.findall(r"(\d+)\s*(GB|TB)\b", name, re.I)}


def could_be(candidate: Offer, offer: Offer) -> bool:
    """Cheap first cut: the offer's name has the candidate's short name and memory/storage sizes, at a plausible price."""
    return (words(stores.short_name(candidate.name)) <= words(offer.name) and sizes(candidate.name) <= sizes(offer.name)
            and offer.price_inr >= candidate.price_inr / 2)


class Verdict(BaseModel):
    number: int
    mismatch: str  # the detail that differs or that the listing leaves out; "" when it is exactly the product


class SameListings(BaseModel):
    listings: list[Verdict]


def same_product(candidate: Offer, offers: list[Offer]) -> list[Offer]:
    """The offers for exactly this product. Code drops the obvious misses; the LLM judges the rest by name, because
    stores write one model's name in different ways and one series name covers several configurations."""
    near = [o for o in offers if o.url != candidate.url and could_be(candidate, o)][:20]
    if not near:
        return []
    listings = "\n".join(f"{i}. {o.name} (₹{o.price_inr:,.0f} on {o.store})" for i, o in enumerate(near, 1))
    answer = agents.ask_llm(SameListings, agents.prompt("same_product"),
                            f"Product:\n{candidate.name}\n\nListings:\n{listings}")
    same = {v.number for v in answer.listings if not v.mismatch.strip()}
    return [near[i - 1] for i in sorted(same) if 1 <= i <= len(near)]


def price(args: PriceArgs, call: Call) -> PriceResult:
    shortlist = ResearchResult.model_validate(call.input["agent.research"])
    prices = []
    for candidate in shortlist.candidates:
        query = stores.short_name(candidate.name)
        try:
            found = search_stores(SearchArgs(product=query, stores=shortlist.stores), call)
            offers, failed = found.offers, found.failed
        except RuntimeError as exc:  # no store found anything: the candidate's own offer still stands
            offers, failed = [], [StoreFailure(store="all", reason=str(exc)[:200])]
        # A fresh observation of the exact same listing replaces its older price,
        # including price increases; a shared URL alone cannot identify a configuration.
        current = next((o for o in offers if o.url == candidate.url
                        and product_identity(o.name) == product_identity(candidate.name)), candidate)
        same = {o.url: o for o in [current] + same_product(candidate, offers)}
        same = {url: o.model_copy(update={"product_id": candidate.product_id}) for url, o in same.items()}
        prices.append(CandidatePrice(name=candidate.name, searched_for=query, offers=len(same), failed=failed,
                                     product_id=candidate.product_id, matched_offers=list(same.values()),
                                     cheapest=min(same.values(), key=lambda o: o.price_inr)))
    identities = resolve_product_ids([p.model_dump() for p in shortlist.candidates], [p.model_dump() for p in prices])
    for p in prices:
        p.product_id = identities[p.name]
        p.cheapest = p.cheapest.model_copy(update={"product_id": p.product_id})
        p.matched_offers = [o.model_copy(update={"product_id": p.product_id}) for o in p.matched_offers]
    return PriceResult(prices=prices)


# --- notify.email ---

class EmailArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=150)


class EmailResult(BaseModel):
    to: str
    subject: str
    pick: str


def email_body(decision: agents.DecisionResult, requirements: dict | None) -> str:
    req = requirements or {}
    budget = f" (budget ₹{req['budget_inr']:,.0f})" if req.get("budget_inr") else ""
    pick = decision.pick
    lines = [f"Recommended {req.get('category') or 'product'}{budget}:", "",
             pick.name, f"₹{pick.price_inr:,.0f} on {pick.store}: {pick.url}", "", f"Why: {pick.why}", ""]
    if decision.runners_up:
        lines += ["Runners-up:"]
        for rank, choice in enumerate(decision.runners_up, 1):
            lines += [f"{rank}. {choice.name}", f"   ₹{choice.price_inr:,.0f} on {choice.store}: {choice.url}",
                      f"   {choice.why}"]
        lines += [""]
    if decision.caveats:
        lines += ["Before you buy:"] + [f"- {caveat}" for caveat in decision.caveats] + [""]
    if decision.issues:
        lines += ["Problems the critic found:"]
        for product in dict.fromkeys(i.product for i in decision.issues):
            lines += [f"{product}:"] + [f"- [{i.severity}] {i.issue}" for i in decision.issues if i.product == product]
    return "\n".join(lines).rstrip() + "\n"


def approved_email(db, run, step_id) -> dict | None:
    from app.auth import auth_mode
    approved = (run.context or {}).get("email_approvals", {}).get(str(step_id)) if run else None
    if approved:
        from app.email_preview import build_preview, preview_digest
        try:
            current = build_preview(db, run, db.get(Step, step_id))
            if approved.get("digest") != preview_digest(approved) or current != approved:
                raise ValueError("Email preview changed; fresh approval is required")
        except (ValueError, KeyError, TypeError) as exc:
            raise NonRetryableToolError("Email preview changed; fresh approval is required") from exc
        return approved
    if auth_mode() == "accounts":
        raise NonRetryableToolError("Email requires a saved preview approval")
    return None


def send_email(args: EmailArgs, call: Call) -> EmailResult:
    """Reserve once before SMTP sends. Uncertain delivery never triggers an automatic resend.

    Connection/authentication failures before the reservation are safe to retry. SMTP cannot
    guarantee exactly-once delivery; a crash after reservation may leave an unsent message.
    """
    decision = agents.DecisionResult.model_validate(call.input["agent.decision"])
    to, subject, body = settings.notify_email, args.subject, email_body(decision, call.requirements)
    uncertain = "Email delivery is uncertain; automatic resend disabled. Check the SMTP inbox/logs before sending again."
    with SessionLocal() as db:
        run = db.get(Run, call.run_id)
        if run and run.status == "ABORTED":
            raise NonRetryableToolError("Email cannot be sent for an aborted run")
        if (call.requirements or {}).get("email_allowed") is False or (run and not email_allowed(run.goal)):
            raise NonRetryableToolError("Email is disabled by the shopper's request")
        # Completed delivery remains idempotent even when a retry carries different arguments.
        existing = db.scalar(select(Notification).where(Notification.step_id == call.step_id))
        if existing and existing.sent_at is not None:
            return EmailResult(to=existing.to_address, subject=existing.subject, pick=decision.pick.name)
        approved = approved_email(db, run, call.step_id)
        if approved:
            to, subject, body = approved["to"], approved["subject"], approved["body"]
        db.execute(insert(Notification)
                   .values(step_id=call.step_id, run_id=call.run_id, to_address=to, subject=subject, body=body)
                   .on_conflict_do_nothing(index_elements=["step_id"]))
        db.commit()
        notification = db.execute(select(Notification).where(Notification.step_id == call.step_id)).scalar_one()
        if approved and (notification.to_address, notification.subject, notification.body) != (to, subject, body):
            raise NonRetryableToolError("Saved notification differs from its approved preview")
        if notification.sent_at is None:
            if notification.attempted_at is not None:
                raise DeliveryUncertain(uncertain)
            message = EmailMessage()
            message["From"], message["To"], message["Subject"] = settings.smtp_from, notification.to_address, notification.subject
            message["Message-ID"] = f"<{call.step_id}@orchestrator.local>"
            message.set_content(notification.body)
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
                if settings.smtp_user:
                    smtp.starttls()
                    smtp.login(settings.smtp_user, settings.smtp_password)
                # Cancellation and reservation use the same run lock. A cancelled run
                # cannot start a delivery while the SMTP connection is being opened.
                db.expire_all()
                run = db.scalar(select(Run).where(Run.id == call.run_id).with_for_update()
                                .execution_options(populate_existing=True))
                if run and run.status == "ABORTED":
                    raise NonRetryableToolError("Email cannot be sent for an aborted run")
                current_approval = approved_email(db, run, call.step_id)
                if current_approval != approved:
                    raise NonRetryableToolError("Email preview approval changed before delivery")
                # Serialize competing workers, then commit the reservation before any message data.
                notification = db.execute(select(Notification).where(Notification.step_id == call.step_id)
                                          .with_for_update().execution_options(populate_existing=True)).scalar_one()
                if notification.sent_at is None:
                    if notification.attempted_at is not None:
                        raise DeliveryUncertain(uncertain)
                    notification.attempted_at = func.now()
                    db.commit()
                    try:
                        smtp.send_message(message)
                        notification.sent_at = func.now()
                        db.commit()  # persist acceptance before SMTP.__exit__ can lose the QUIT reply
                    except Exception as exc:
                        db.rollback()
                        raise DeliveryUncertain(uncertain) from exc
    return EmailResult(to=notification.to_address, subject=notification.subject, pick=decision.pick.name)


TOOLS: dict[str, Tool] = {tool.name: tool for tool in [
    Tool("agent.research",
         "Research agent: searches the stores for the kind of product the shopper wants and returns a shortlist of "
         "the best-rated products within the budget from the requirements. The first step of a shopping research plan.",
         ResearchArgs, ResearchResult, research),
    Tool("agent.price",
         "Price agent: searches every store for each product on the shortlist and returns its cheapest offer.",
         PriceArgs, PriceResult, price, input_from=("agent.research",)),
    Tool("agent.specs",
         "Specs agent: reads each shortlisted product's page and searches the web for its specifications, and gives "
         "each product's value for every criterion in the requirements, with its source.",
         agents.SpecsArgs, agents.SpecsResult, agents.specs, input_from=("agent.research", "agent.price")),
    Tool("agent.review",
         "Review agent: reads each shortlisted product's customer reviews and review articles on the web, and lists "
         "its pros and cons, with sources.",
         agents.ReviewArgs, agents.ReviewResult, agents.review, input_from=("agent.research", "agent.price")),
    Tool("agent.critic",
         "Critic agent: checks every shortlisted product against the requirements and criteria, using its price, "
         "specs and reviews, and lists each one's problems.",
         agents.CriticArgs, agents.CriticResult, agents.critic,
         input_from=("agent.price", "agent.specs", "agent.review")),
    Tool("agent.decision",
         "Decision agent: picks the best product for the shopper, with why, runners-up and caveats.",
         agents.DecisionArgs, agents.DecisionResult, agents.decision, input_from=("agent.critic",)),
    Tool("notify.email", "Emails the operator the recommendation: the pick and why, runners-up and the critic's issues.",
         EmailArgs, EmailResult, send_email, requires_approval=True, input_from=("agent.decision",)),
]}


def sync_registry() -> None:
    """Copies the definitions above into tool_registry. The table only owns `active`, the runtime on/off switch."""
    with SessionLocal() as db:
        for tool in TOOLS.values():
            values = {"description": tool.description, "argument_schema": tool.args_model.model_json_schema(),
                      "requires_approval": tool.requires_approval}
            db.execute(insert(ToolRegistry).values(name=tool.name, active=True, **values)
                       .on_conflict_do_update(index_elements=["name"], set_=values))
        db.commit()


def active_tools() -> dict[str, Tool]:
    """The tools the planner may use: defined in code and switched on in tool_registry."""
    with SessionLocal() as db:
        active = set(db.execute(select(ToolRegistry.name).where(ToolRegistry.active.is_(True))).scalars())
    return {name: tool for name, tool in TOOLS.items() if name in active}
