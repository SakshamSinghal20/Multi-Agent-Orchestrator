"""Web search and page reading for the agents.

Search goes through a local SearXNG (compose.yaml), which spreads queries over several engines: scraping one engine
directly gets rate-limited within a few queries, and a run makes dozens."""

import re
import time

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


def page_text(url: str, limit: int = 4000) -> str:
    """A page's visible text, cut to `limit` characters so it fits the LLM's context. Plain HTTP first, then the
    browser when HTTP is blocked or the page renders its text with JavaScript."""
    text = ""
    try:
        text = visible_text(stores.fetch_http(url))
    except httpx.HTTPError:
        pass
    if len(text) < 500:
        text = visible_text(stores.fetch_browser(url))
    return text[:limit]
