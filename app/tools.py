"""The tool catalog the planner chooses from. The pipeline knows nothing else about tools."""

import re
import smtplib
import statistics
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app import stores
from app.config import settings
from app.db import Notification, SessionLocal, ToolRegistry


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


# --- stores.search ---

StoreName = Literal["amazon", "flipkart", "reliancedigital", "vijaysales"]


class Offer(BaseModel):
    store: str
    name: str
    price_inr: float
    url: str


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
    for store in dict.fromkeys(args.stores):
        try:
            found = stores.search_store(store, args.product)
            offers += found
            if not found:
                failed.append(StoreFailure(store=store, reason="no results found"))
        except Exception as exc:  # one store being down or blocking us doesn't stop the others
            failed.append(StoreFailure(store=store, reason=f"{type(exc).__name__}: {exc}"[:200]))
    if not offers:
        raise RuntimeError("No store returned results: " + "; ".join(f"{f.store}: {f.reason}" for f in failed))
    return SearchResult(product=args.product, offers=offers, failed=failed)


# --- offers.compare ---

class CompareArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product: str = Field(min_length=2, max_length=100, description="The exact product the offers must be for")
    max_price: float | None = Field(default=None, gt=0, description="Budget in rupees, if the goal gives one")
    top: int = Field(default=3, ge=1, le=10)


class RankedOffer(Offer):
    under_max_price: bool | None


class CompareResult(BaseModel):
    product: str
    max_price: float | None
    offers: list[RankedOffer]  # cheapest first
    dropped: int  # other products, accessories and duplicates


def words(text: str) -> set[str]:
    """Lowercase words, with "WH-1000XM5" -> "wh1000xm5" and "128 GB" -> "128gb", so names compare across stores."""
    text = re.sub(r"(?<=[a-z0-9])[-/](?=[a-z0-9])", "", text.lower())
    text = re.sub(r"(\d)\s+(gb|tb|mb|mah|w|hz|inch)\b", r"\1\2", text)
    return set(re.findall(r"[a-z0-9]+", text))


def compare_offers(args: CompareArgs, call: Call) -> CompareResult:
    found = [Offer.model_validate(offer) for offer in call.input["stores.search"]["offers"]]
    # ponytail: "every word of the product is a word of the name" + "not under half the median price" keeps out other
    # models (iPhone 16e for iPhone 16) and accessories, but not supersets (iPhone 16 Pro). Good enough for a
    # shortlist a human reads; an LLM judge per offer if it lets junk through.
    wanted = words(args.product)
    matching = [o for o in found if wanted <= words(o.name)]
    if matching:
        floor = statistics.median(o.price_inr for o in matching) / 2
        matching = [o for o in matching if o.price_inr >= floor]
    unique = {o.url: o for o in sorted(matching, key=lambda o: o.price_inr, reverse=True)}  # keeps the cheapest per URL
    ranked = sorted(unique.values(), key=lambda o: o.price_inr)[:args.top]
    return CompareResult(
        product=args.product, max_price=args.max_price, dropped=len(found) - len(unique),
        offers=[RankedOffer(**o.model_dump(), under_max_price=None if args.max_price is None else o.price_inr <= args.max_price)
                for o in ranked],
    )


# --- notify.email ---

class EmailArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=150)


class EmailResult(BaseModel):
    to: str
    subject: str
    offers: int


def email_body(compared: CompareResult) -> str:
    if not compared.offers:
        return f"No offers found for {compared.product}."
    lines = [f"Best offers for {compared.product}"
             + (f" (budget ₹{compared.max_price:,.0f})" if compared.max_price else "") + ":", ""]
    for rank, offer in enumerate(compared.offers, 1):
        flag = "" if offer.under_max_price is None else ("  [within budget]" if offer.under_max_price else "  [over budget]")
        lines += [f"{rank}. ₹{offer.price_inr:,.0f} on {offer.store}{flag}", f"   {offer.name}", f"   {offer.url}", ""]
    return "\n".join(lines)


def send_email(args: EmailArgs, call: Call) -> EmailResult:
    """One email per step: a row keyed by the step is written first and marked sent once SMTP accepts the email, so a
    retry after that sends nothing. Only a crash between SMTP accepting it and the mark can send it twice."""
    compared = CompareResult.model_validate(call.input["offers.compare"])
    to, body = settings.notify_email, email_body(compared)
    with SessionLocal() as db:
        db.execute(insert(Notification)
                   .values(step_id=call.step_id, run_id=call.run_id, to_address=to, subject=args.subject, body=body)
                   .on_conflict_do_nothing(index_elements=["step_id"]))
        db.commit()
        notification = db.execute(select(Notification).where(Notification.step_id == call.step_id)).scalar_one()
        if notification.sent_at is None:
            message = EmailMessage()
            message["From"], message["To"], message["Subject"] = settings.smtp_from, notification.to_address, notification.subject
            message.set_content(notification.body)
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
                if settings.smtp_user:
                    smtp.starttls()
                    smtp.login(settings.smtp_user, settings.smtp_password)
                smtp.send_message(message)
            notification.sent_at = func.now()
            db.commit()
    return EmailResult(to=notification.to_address, subject=notification.subject, offers=len(compared.offers))


TOOLS: dict[str, Tool] = {tool.name: tool for tool in [
    Tool("stores.search",
         "Searches Indian online stores (Amazon, Flipkart, Reliance Digital, Vijay Sales) for a product and returns "
         "their top results with prices. Results include other models and accessories; compare them before use.",
         SearchArgs, SearchResult, search_stores),
    Tool("offers.compare",
         "Keeps only the offers for exactly this product, drops accessories and duplicates, and ranks them "
         "cheapest first, flagging which are within max_price.",
         CompareArgs, CompareResult, compare_offers, input_from=("stores.search",)),
    Tool("notify.email", "Emails the operator the ranked offers, with prices and links.",
         EmailArgs, EmailResult, send_email, requires_approval=True, input_from=("offers.compare",)),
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
