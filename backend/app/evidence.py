"""Application-owned provenance. A matching quote is traceability, not proof of truth."""

import hashlib
import re
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator


def normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def product_identity(name: str) -> str:
    """Conservative identity: normalize punctuation, retain every word and number.

    Does not infer configurations from a series name. Cross-store aliases need the
    existing same-product check, not fuzzy name similarity.
    """
    tokens = re.findall(r"[a-z]+|\d+", name.casefold())
    return "product_" + hashlib.sha256(" ".join(tokens).encode()).hexdigest()[:20]


def resolve_product_ids(candidates: list[dict], prices: list[dict]) -> dict[str, str]:
    """Unify only aliases explicitly linked by a completed same-product price check.

    Match both the listing URL and its full title so shared retailer URLs alone
    cannot collapse different configurations.
    """
    ids = {p["name"]: p.get("product_id") or product_identity(p["name"]) for p in candidates}
    parent = {identity: identity for identity in ids.values()}

    def root(identity):
        while parent[identity] != identity:
            identity = parent[identity]
        return identity

    listings = {(p["url"], product_identity(p["name"])): ids[p["name"]] for p in candidates}
    for row in prices:
        if row.get("name") not in ids:
            continue
        for offer in row.get("matched_offers", []):
            other = listings.get((offer.get("url"), product_identity(offer.get("name", ""))))
            if other:
                left, right = root(ids[row["name"]]), root(other)
                parent[max(left, right)] = min(left, right)
    return {name: root(identity) for name, identity in ids.items()}


class Evidence(BaseModel):
    id: str
    product_id: str
    claim: str
    source_url: str
    evidence_quote: str
    source_text: str
    retrieved_at: datetime
    source_kind: Literal["page", "snippet", "listing"] = "page"

    @field_validator("retrieved_at")
    @classmethod
    def aware_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Evidence retrieval time must include a timezone")
        return value


def capture_evidence(product_id: str, claim: str, url: str, quote: str, source: str,
                     retrieved_at: datetime, source_kind: str = "page") -> Evidence | None:
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or not claim.strip()
            or not quote.strip() or normalize(quote) not in normalize(source)):
        return None
    match = re.search(r"\s+".join(re.escape(word) for word in quote.split()), source, re.I)
    if match is None:
        return None
    quote = match.group()  # persist the fetched characters, not the model's normalized rendering
    # Retain the exact fetched excerpt; only bounded excerpts are supplied by callers.
    key = "\n".join((product_id, claim, url, quote, retrieved_at.isoformat()))
    return Evidence(id="evidence_" + hashlib.sha256(key.encode()).hexdigest()[:20], product_id=product_id,
                    claim=claim, source_url=url, evidence_quote=quote, source_text=source,
                    retrieved_at=retrieved_at, source_kind=source_kind)


def valid_evidence(value: dict | Evidence, product_id: str, claim: str | None = None) -> bool:
    """Recheck persisted records before reuse, including product and claim binding."""
    try:
        e = Evidence.model_validate(value)
        return (e.product_id == product_id and (claim is None or normalize(e.claim) == normalize(claim))
                and capture_evidence(e.product_id, e.claim, e.source_url, e.evidence_quote,
                                     e.source_text, e.retrieved_at, e.source_kind) is not None)
    except (ValueError, TypeError):
        return False


class Verification(BaseModel):
    status: Literal["checked", "needs_review"] = "needs_review"
    checks: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
