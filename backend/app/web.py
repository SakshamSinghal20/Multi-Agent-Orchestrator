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

from app import stores, runtime
from app.runtime import SourceText, SearchHit, source_time
from app.config import settings

RETRY_SECONDS = 5


def search(query: str, n: int = 5) -> list[dict]:
    return runtime.cached('search', (query, n), lambda: _search(query, n), ttl=120)


def _search(query: str, n: int) -> list[dict]:
    with runtime.measure('search'):
        return _search_network(query, n)


def _search_network(query: str, n: int) -> list[dict]:
    """The top results as [{title, url, snippet}]. No results usually means SearXNG benched its engines for a few
    seconds after errors, so it's asked once more."""
    for attempt in range(2):
        if attempt:
            time.sleep(RETRY_SECONDS)
        response = httpx.get(f"{settings.searxng_url}/search", timeout=30,
                             params={"q": query, "format": "json", "language": "en-IN", "safesearch": 2})
        response.raise_for_status()
        if results := response.json()["results"]:
            return [SearchHit({"title": r.get("title", ""), "url": r["url"], "snippet": r.get("content", "")}) for r in results[:n]]
    return []


def relevant_result(result: dict, subject: str) -> bool:
    """Require subject evidence in the search title/snippet before fetching or citing it.

    This conservative lexical check may miss relevant pages; missing evidence is preferable
    to handing the agents unrelated search results. It is not a content safety classifier.
    """
    def tokens(text):
        text = re.sub(r"(?<=[a-z0-9])[-/](?=[a-z0-9])", "", text.lower())
        return {w[:-1] if w.endswith("s") and len(w) > 3 else w
                for w in re.findall(r"[a-z0-9]+", text) if len(w) > 1}
    wanted = tokens(subject) - {"for", "and", "the", "with", "how", "to", "choose", "buying", "guide", "review", "specification"}
    evidence = tokens(result.get("title", "") + " " + result.get("snippet", ""))
    # Model numbers must match, not just a popular brand on an unrelated homepage.
    models = {w for w in wanted if any(c.isdigit() for c in w)}
    return bool(wanted) and models <= evidence and len(wanted & evidence) >= max(1, (2 * len(wanted) + 2) // 3)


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


def page_text(url: str, limit: int = 4000, focus: list[str] = (), refresh: bool = False) -> str:
    """A page's visible text, cut to `limit` characters so it fits the LLM's context: its start, or the parts around
    the `focus` words. Plain HTTP first, then the browser when HTTP is blocked or the page renders its text with
    JavaScript."""
    # Every request is checked, redirects and the browser's included. ponytail: not DNS rebinding (a name that
    # resolves public when checked and private when fetched); pin the resolved address if this leaves a dev box.
    if not is_public(url):
        raise ValueError(f"not a public web page: {url}")
    text = runtime.cached('page', url, lambda: _page_source(url), refresh=refresh)
    return SourceText(excerpt(text, list(focus), limit), source_time(text), 'page')


def _page_source(url: str) -> SourceText:
    with runtime.measure('page_fetch'):
        return _fetch_page_source(url)


def _fetch_page_source(url: str) -> SourceText:
    text = ""
    try:
        text = visible_text(stores.fetch_http(url, allowed=is_public))
    except httpx.HTTPError:
        pass
    if len(text) < 500:
        text = visible_text(stores.fetch_browser(url, allowed=is_public))
    return SourceText(text[:200_000])  # bound retained page text as well as the number of cached entries
