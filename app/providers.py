"""Registered tools and provider adapters for the first pricing workflow."""

import ipaddress
import re
import smtplib
import socket
from email.message import EmailMessage
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, ValidationError

from app.config import settings


TOOL_REGISTRY = {
    "pricing.research": {"description": "Collect three pricing source snapshots", "irreversible": False},
    "report.create": {"description": "Create a cited comparison report", "irreversible": False},
    "email.send": {"description": "Deliver the report by email", "irreversible": True},
}


class PlanItem(BaseModel):
    name: str = Field(min_length=3)
    tool: str
    args: dict = Field(default_factory=dict)


class Plan(BaseModel):
    steps: list[PlanItem] = Field(min_length=1)


def create_plan(goal: str, source_urls: list[str], recipient: str) -> list[dict]:
    """Local planner provider. Its JSON passes the same registry gate as any LLM response."""
    if not re.search(r"\bpric(?:e|es|ing)\b", goal, re.IGNORECASE):
        raise ValueError("The local planner supports pricing research goals only")
    candidate = {
        "steps": [
            {"name": "Collect pricing evidence", "tool": "pricing.research", "args": {"source_urls": source_urls}},
            {"name": "Write comparison report", "tool": "report.create", "args": {"goal": goal}},
            {"name": "Deliver report", "tool": "email.send", "args": {"recipient": recipient}},
        ]
    }
    try:
        plan = Plan.model_validate(candidate)
    except ValidationError as exc:
        raise ValueError(f"Planner returned invalid JSON: {exc}") from exc
    for item in plan.steps:
        if item.tool not in TOOL_REGISTRY:
            raise ValueError(f"Planner referenced unknown tool: {item.tool}")
    return [item.model_dump() for item in plan.steps]


DEMO_SOURCES = [
    {"name": "Harbor CRM", "url": "demo://harbor-crm/pricing", "price": "$24 / user / month", "detail": "Starter plan; annual billing", "sample": True},
    {"name": "Pine Desk", "url": "demo://pine-desk/pricing", "price": "$29 / user / month", "detail": "Team plan; monthly billing", "sample": True},
    {"name": "Slate Sales", "url": "demo://slate-sales/pricing", "price": "$32 / user / month", "detail": "Growth plan; monthly billing", "sample": True},
]


def _validate_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Sources must be public HTTPS URLs without credentials")
    if parsed.port not in (None, 443):
        raise ValueError("Only the standard HTTPS port is allowed")
    if not settings.allowed_source_domains or parsed.hostname.lower() not in settings.allowed_source_domains:
        raise ValueError("This source domain is not on ALLOWED_SOURCE_DOMAINS")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve {parsed.hostname}") from exc
    if not addresses:
        raise ValueError(f"Could not resolve {parsed.hostname}")
    for item in addresses:
        address = ipaddress.ip_address(item[4][0])
        if not address.is_global:
            raise ValueError("Private and local addresses are not allowed as research sources")


def collect_sources(urls: list[str]) -> list[dict]:
    if not urls:
        return DEMO_SOURCES
    if len(urls) != 3:
        raise ValueError("Enter exactly three source URLs, or leave all three blank for sample data")
    records: list[dict] = []
    with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
        for url in urls:
            _validate_public_url(url)
            response = client.get(url, headers={"User-Agent": "OrchestratorResearch/0.1"})
            if response.is_redirect:
                raise ValueError(f"Redirects are blocked for source safety: {url}")
            response.raise_for_status()
            if "html" not in response.headers.get("content-type", "").lower():
                raise ValueError(f"The source is not an HTML page: {url}")
            if len(response.content) > 1_000_000:
                raise ValueError(f"The source is larger than 1 MB: {url}")
            soup = BeautifulSoup(response.text, "html.parser")
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            title = soup.title.get_text(" ", strip=True) if soup.title else urlparse(url).hostname
            body = " ".join(soup.stripped_strings)
            prices = list(dict.fromkeys(re.findall(r"(?:\$|€|£)\s?\d[\d,.]*(?:\s*/\s*(?:mo|month|yr|year))?", body)))[:8]
            records.append({
                "name": title[:120], "url": url, "price": ", ".join(prices) if prices else "Not found",
                "detail": body[:800], "sample": False,
            })
    return records


def build_report(goal: str, sources: list[dict]) -> str:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    lines = ["Pricing research report", f"Goal: {goal}", f"Retrieved: {now}", ""]
    if any(source.get("sample") for source in sources):
        lines.extend(["DEMO DATA — fictional companies and prices", ""])
    for index, source in enumerate(sources, 1):
        lines.extend([
            f"{index}. {source['name']}",
            f"Source: {source['url']}",
            f"Price strings found: {source['price']}",
            f"Evidence excerpt: {source['detail']}",
            "",
        ])
    lines.append("Prices are unverified text excerpts. Check billing periods, currency, and plan terms before using this comparison for a decision.")
    return "\n".join(lines)


def send_email(recipient: str, subject: str, body: str) -> str:
    """SMTP is optional; the demo provider records a durable local outbox item."""
    if settings.delivery_mode == "demo":
        return "DEMO-OUTBOX"
    validate_delivery(recipient)
    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
        if settings.smtp_starttls:
            smtp.starttls()
        smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(message)
    return message["Message-ID"] or "SMTP-ACCEPTED"


def validate_delivery(recipient: str) -> None:
    if settings.delivery_mode == "demo":
        return
    if settings.delivery_mode != "smtp":
        raise ValueError("DELIVERY_MODE must be demo or smtp")
    if not all((settings.smtp_host, settings.smtp_from, settings.smtp_username, settings.smtp_password)):
        raise ValueError("SMTP delivery requires host, from, username, and password")
    if not settings.allowed_recipients or recipient.lower() not in settings.allowed_recipients:
        raise ValueError("SMTP recipient is not on ALLOWED_RECIPIENTS")
