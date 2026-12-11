"""The Search agent: queries, sources, citations and failures. SearXNG and the pages are faked."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.assistant import registry, search_agent
from conftest import events


@pytest.fixture
def web_results(monkeypatch):
    """Two queries' results (one URL in both) and page text for each URL; a URL mapped to an Exception fails."""
    seen = {"pages": {}, "searched": []}

    def search(query, n):
        seen["searched"].append(query)
        if isinstance(seen.get("search"), Exception):
            raise seen["search"]
        return [{"title": "bad", "url": "javascript:alert(1)", "snippet": ""}] + [
            {"title": f"{query} {i}", "url": f"https://example.com/{query[-1]}{i}" if i else "https://example.com/same",
             "snippet": f"snippet {query} {i}"} for i in range(n)]

    def read(url):
        page = seen["pages"].get(url, "")
        if isinstance(page, Exception):
            raise page
        return page
    monkeypatch.setattr(search_agent.web, "search", search)
    monkeypatch.setattr(search_agent, "read_page", read)
    return seen


def test_search_streams_status_sources_and_saves_the_citations(people, model, web_results):
    alice = people[0]
    model["route"] = "search"
    web_results["pages"] = {"https://example.com/same": "menu menu " * 50 + "the launch price is 999 dollars",
                            "https://example.com/e1": RuntimeError("blocked")}
    model["script"] = ["Around 999 dollars [1]."]
    chat = alice.post("/api/v1/chats").json()
    got = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "launch price"}))
    assert [name for name, _ in got] == ["start", "status", "status", "sources", "token", "done"]
    assert got[0][1]["agent"] == "search" and web_results["searched"] == ["launch price"]
    assert all("Conversation so far:" not in request for request in model["asked"])
    assert got[1][1]["text"] == "Searching the web for “launch price”"
    sources = got[3][1]["sources"]
    assert len(sources) == search_agent.SEARCH_RESULTS and sources[0] == {"title": "launch price 0", "url": "https://example.com/same"}
    question = model["messages"][-1].content
    assert question.startswith("Web sources:\n\n[1] launch price 0\nhttps://example.com/same\nsnippet launch price 0\n")
    assert "the launch price is 999 dollars" in question and "Question: launch price" in question
    assert "[2] launch price 1\nhttps://example.com/e1\nsnippet launch price 1\n\n[3]" in question  # a failed read keeps the snippet
    saved = alice.get(f"/api/v1/chats/{chat['id']}").json()["messages"][-1]
    assert saved["sources"] == sources and saved["agent"] == "search" and saved["status"] == "complete"


def test_search_follow_ups_get_written_queries_and_mix_results(people, model, web_results, monkeypatch):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "Tell me about the Pixel 9"})
    asked = []

    def ask(schema, system, human):
        asked.append(human)
        return schema(agent="search") if "agent" in schema.model_fields else schema(queries=["price a", "price b"])
    monkeypatch.setattr(registry, "ask_llm", ask)
    monkeypatch.setattr(search_agent, "ask_llm", ask)
    got = dict(events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "and its price?"})))
    route_call, query_call = asked
    assert "Assistant (chat agent): Hello, world" in route_call  # the router sees which agent wrote the last reply
    assert "User: Tell me about the Pixel 9" in query_call and "New message:\nand its price?" in query_call
    urls = [s["url"] for s in got["sources"]["sources"]]
    assert urls[:3] == ["https://example.com/same", "https://example.com/a1", "https://example.com/b1"]  # interleaved, no repeats
    assert len(urls) == len(set(urls)) == search_agent.SEARCH_RESULTS and "javascript:alert(1)" not in urls  # http(s) only


def test_search_reports_an_unavailable_search_service(people, model, web_results):
    alice = people[0]
    web_results["search"] = RuntimeError("connection refused")
    chat = alice.post("/api/v1/chats").json()
    got = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "news today", "agent": "search"}))
    assert got[-1][0] == "error" and got[-1][1]["error"].startswith("Web search isn't available right now")
    assert got[-1][1]["message"]["status"] == "failed" and got[-1][1]["message"]["sources"] is None


def test_search_queries_fall_back_to_the_message(monkeypatch):
    monkeypatch.setattr(search_agent, "ask_llm", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    assert search_agent.search_queries([HumanMessage("hi"), AIMessage("hello")], "and tomorrow?") == ["and tomorrow?"]


def test_a_slow_page_keeps_its_snippet(monkeypatch):
    import threading
    release = threading.Event()
    monkeypatch.setattr(search_agent, "READ_SECONDS", 0.2)
    monkeypatch.setattr(search_agent, "read_page", lambda url: release.wait(5) and "late text")
    sources = [{"title": "t", "url": "https://example.com", "text": "snippet"}]
    with ThreadPoolExecutor(2) as pool:
        search_agent.read_sources(sources, ["query"], pool)
        release.set()
    assert sources[0]["text"] == "snippet"


def test_empty_search_does_not_wait_for_a_model_answer(monkeypatch):
    monkeypatch.setattr(search_agent, "search_queries", lambda *_: ["no matches"])
    monkeypatch.setattr(search_agent.web, "search", lambda *_: [])
    monkeypatch.setattr(search_agent, "stream_chain", lambda *_: pytest.fail("No sources to summarize"))
    got = list(search_agent.reply([], "no matches"))
    assert "couldn't find" in got[-1]
