"""Web search and page reading for the agents.

Search goes through a local SearXNG (compose.yaml), which spreads queries over several engines: scraping one engine
directly gets rate-limited within a few queries, and a run makes dozens."""

import ipaddress
import re
import socket
import time
from urllib.parse import urlsplit

import httpx
from selectolax.lexbor import LexborHTMLParser

from app import stores
from app.config import settings

RETRY_SECONDS = 5


def search(query: str, n: int = 5) -> list[dict]:
    """The top results as [{title, url, snippet}]. No results usually means SearXNG benched its engines for a few
    seconds after errors, so it's asked once more."""
    for attempt in range(2):
        if attempt:
            time.sleep(RETRY_SECONDS)
        response = httpx.get(f"{settings.searxng_url}/search", timeout=30,
                             params={"q": query, "format": "json", "language": "en-IN"})
        response.raise_for_status()
        if results := response.json()["results"]:
            return [{"title": r.get("title", ""), "url": r["url"], "snippet": r.get("content", "")} for r in results[:n]]
    return []


def visible_text(html: str) -> str:
    tree = LexborHTMLParser(html)
    tree.strip_tags(["script", "style", "noscript", "svg", "nav", "header", "footer", "form", "iframe"])
    return re.sub(r"\s+", " ", (tree.body or tree.root).text(separator=" ")).strip()


def is_public(url: str) -> bool:
    """http(s) on a public address only. URLs come from search results, so one must never make the worker read a local
    service (the API, Postgres, Mailpit, Ollama) or a cloud metadata address."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(parts.hostname, None)}
    except (socket.gaierror, UnicodeError):
        return False
    return all(ipaddress.ip_address(address.split("%")[0]).is_global for address in addresses)


def excerpt(text: str, focus: list[str], limit: int) -> str:
    """The parts of `text` around the focus words, in page order, up to `limit` characters. Product pages bury what
    matters under menus and offers (Amazon's specs start ~10k characters in). The start of the text if none occur."""
    spans = sorted((max(0, m.start() - 100), m.start() + 500)
                   for word in focus for m in re.finditer(rf"\b{re.escape(word)}\b", text, re.I))
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return " … ".join(text[start:end] for start, end in merged)[:limit] if merged else text[:limit]


def page_text(url: str, limit: int = 4000, focus: list[str] = ()) -> str:
    """A page's visible text, cut to `limit` characters so it fits the LLM's context: its start, or the parts around
    the `focus` words. Plain HTTP first, then the browser when HTTP is blocked or the page renders its text with
    JavaScript."""
    # Every request is checked, redirects and the browser's included. ponytail: not DNS rebinding (a name that
    # resolves public when checked and private when fetched); pin the resolved address if this leaves a dev box.
    if not is_public(url):
        raise ValueError(f"not a public web page: {url}")
    text = ""
    try:
        text = visible_text(stores.fetch_http(url, allowed=is_public))
    except httpx.HTTPError:
        pass
    if len(text) < 500:
        text = visible_text(stores.fetch_browser(url, allowed=is_public))
    return excerpt(text, list(focus), limit)
