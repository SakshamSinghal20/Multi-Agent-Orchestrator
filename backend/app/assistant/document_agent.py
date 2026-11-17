"""The Docs agent: answers questions about the PDFs attached to the chat, citing the pages it used.

It finds the passages closest in meaning to the question (documents.py), streams an answer that cites them as [1],
[2]..., and sends the passages as `sources` so each citation opens the PDF at its page.
"""
from itertools import chain, zip_longest

from langchain_core.messages import HumanMessage, SystemMessage

from app.assistant import documents
from app.assistant.base import Event, ReplyError, recent, today
from app.llm import prompt, stream_chain

HISTORY_CHARS = 4000  # the passages take most of the token budget
PASSAGES = 6
FOLLOW_UP_WORDS = 12  # a message this short may lean on the previous question ("and on page 5?")


def router_context(chat_id) -> str | None:
    """What the router sees about this chat's documents, so "how long does the battery last?" goes here when a
    laptop manual is attached. None (no documents) keeps the router from offering this agent."""
    attached = documents.listed(chat_id)
    if not attached:
        return None
    return "Attached here: " + "; ".join(
        f"{d.filename} ({d.pages} pages), which begins “{documents.opening(d.id)}”" for d in attached) + "."


def find_passages(history, content, chat_id):
    """The passages for the message. A short follow-up is also searched together with the previous question, and
    the two result lists are interleaved, so "and on page 5?" finds its subject and "And travel claims?" still finds
    travel claims."""
    queries = [content]
    earlier = [m.content for m in history if m.type == "human"][-1:]
    if earlier and len(content.split()) <= FOLLOW_UP_WORDS:
        queries.append(f"{earlier[0]} {content}")
    found, seen = [], set()
    for hit in chain.from_iterable(zip_longest(*(documents.search(chat_id, q, PASSAGES) for q in queries))):
        if hit and hit[1].id not in seen and len(found) < PASSAGES:
            seen.add(hit[1].id)
            found.append(hit)
    return found


def reply(history, content, chat_id):
    attached = documents.listed(chat_id)
    if not attached:
        raise ReplyError("There are no documents in this chat yet. Attach a PDF with the paperclip, then ask again.")
    yield Event("status", {"text": f"Searching {len(attached)} document{'s' if len(attached) > 1 else ''}"})
    found = find_passages(history, content, chat_id)
    yield Event("sources", {"sources": [
        {"title": document.filename, "detail": f"Page {chunk.page}",
         "url": f"/api/v1/chats/{chat_id}/documents/{document.id}/file#page={chunk.page}"}
        for document, chunk in found]})
    numbered = "\n\n".join(f"[{n}] {document.filename}, page {chunk.page}\n{chunk.content}"
                           for n, (document, chunk) in enumerate(found, 1))
    names = ", ".join(f"{d.filename} ({d.pages} pages)" for d in attached)
    system = prompt("documents").replace("{today}", today()).replace("{documents}", names)
    yield from stream_chain([SystemMessage(system), *recent(history, HISTORY_CHARS),
                             HumanMessage(f"Passages:\n\n{numbered}\n\nQuestion: {content}")])
