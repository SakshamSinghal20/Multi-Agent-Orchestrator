"""The Search agent: answers from the web, citing numbered sources.

It has the model write one or two search queries, searches SearXNG, reads the top pages past their snippets, then
streams an answer that cites the sources as [1], [2]... The sources reach the reader (and are saved) as a `sources`
event, so the app can link each citation.
"""
import logging
import re
from concurrent.futures import ThreadPoolExecutor, wait
from itertools import chain, zip_longest

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app import web
from app.assistant.base import Event, ReplyError, recent, today
from app.llm import ask_llm, prompt, stream_chain
from app.stores import fetch_http

log = logging.getLogger(__name__)
SEARCH_RESULTS = 6  # sources per answer, numbered [1]..[6]
READ_PAGES = 3  # the top results are read past their snippet
PAGE_CHARS = 900
SEARCH_SECONDS = 10
READ_SECONDS = 3  # a slow page falls back to its snippet rather than holding up the answer
SEARCH_HISTORY_CHARS = 4000  # sources take most of the token budget


class SearchQueries(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=2)


def search_queries(history, content):
    """Use the message directly unless conversation context is needed to rewrite it."""
    direct = " ".join(content.split())[:200]
    if not history and len(content) <= 200:
        return [direct]
    turns = "\n".join(f"{'User' if isinstance(m, HumanMessage) else 'Assistant'}: {m.content[:500]}"
                      for m in history[-4:])
    try:
        made = ask_llm(SearchQueries, prompt("search_queries").replace("{today}", today()),
                       f"Conversation so far:\n{turns or '(none)'}\n\nNew message:\n{content}")
        return [q.strip()[:200] for q in made.queries if q.strip()][:2] or [direct]
    except Exception:
        log.exception("writing search queries failed; searching the message")
        return [direct]


def read_page(url):
    # fetch_http checks every request, redirects included, so a result can't point the server at a private address.
    return web.visible_text(fetch_http(url, allowed=web.is_public))


def find_sources(queries, pool):
    """Results from each query in turn, without repeats. An error from some queries is survivable; from all of them
    it means the search service is down."""
    futures = [pool.submit(web.search, q, SEARCH_RESULTS) for q in queries]
    done, _ = wait(futures, timeout=SEARCH_SECONDS)
    lists = [f.result() for f in futures if f in done and not f.exception()]
    if not lists:
        log.error("web search returned no successful response within %s seconds", SEARCH_SECONDS)
        raise ReplyError("Web search isn't available right now. Try again in a minute, or ask the Chat agent.")
    sources, seen = [], set()
    for hit in chain.from_iterable(zip_longest(*lists)):
        if hit and hit["url"].lower().startswith(("https://", "http://")) and hit["url"] not in seen \
                and len(sources) < SEARCH_RESULTS:
            seen.add(hit["url"])
            sources.append({"title": hit["title"].strip() or hit["url"], "url": hit["url"], "text": hit["snippet"]})
    return sources


def read_sources(sources, queries, pool):
    """Adds the parts of the top pages around the query words to their snippets, in place."""
    focus = sorted({w for q in queries for w in re.findall(r"\w{4,}", q.lower())})
    pages = {pool.submit(read_page, s["url"]): s for s in sources[:READ_PAGES]}
    done, _ = wait(pages, timeout=READ_SECONDS)
    for future in done:
        if not future.exception() and (text := web.excerpt(future.result(), focus, PAGE_CHARS)):
            pages[future]["text"] = f"{pages[future]['text']}\n{text}".strip()


def reply(history, content, chat_id=None):
    queries = search_queries(history, content)
    yield Event("status", {"text": f"Searching the web for “{queries[0]}”"})
    pool = ThreadPoolExecutor(max_workers=READ_PAGES + 2)
    try:
        sources = find_sources(queries, pool)
        if sources:
            yield Event("status", {"text": f"Reading {min(len(sources), READ_PAGES)} of {len(sources)} results"})
            read_sources(sources, queries, pool)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # a page still loading is abandoned, not waited for
    yield Event("sources", {"sources": [{"title": s["title"], "url": s["url"]} for s in sources]})
    if not sources:
        yield "I couldn't find any web sources for that query. Try a more specific name or different wording."
        return
    numbered = "\n\n".join(f"[{n}] {s['title']}\n{s['url']}\n{s['text']}" for n, s in enumerate(sources, 1))
    question = f"Web sources:\n\n{numbered}\n\nQuestion: {content}"
    system = prompt("search").replace("{today}", today())
    yield from stream_chain([SystemMessage(system), *recent(history, SEARCH_HISTORY_CHARS), HumanMessage(question)])
