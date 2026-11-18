"""The assistant's agents, and the router that picks one for each message.

To add an agent: write a module with a `reply(history, message, chat_id)` generator (see base.py) and add it to AGENTS
with a description the router can choose by.
"""
import logging
from collections.abc import Sequence
from typing import Literal

from langchain_core.messages import BaseMessage
from pydantic import create_model

from app.assistant import chat_agent, code_agent, datasets, deep_agent, document_agent, search_agent
from app.assistant.base import Agent
from app.llm import ask_llm, prompt

log = logging.getLogger(__name__)

AGENTS = {a.id: a for a in [
    Agent("chat", "Chat", "General conversation: explanations, advice, writing, brainstorming and questions that "
          "don't depend on recent events.", chat_agent.reply),
    Agent("search", "Search", "Answers from the web with cited sources: news, recent events, prices, releases, "
          "schedules, sports, weather, and facts that may have changed or should be checked.", search_agent.reply),
    Agent("code", "Code", "Writes, runs and fixes code: programs, scripts, websites and small apps in any common "
          "language, kept in a workspace for this conversation; also changes or explains code it wrote.",
          code_agent.reply),
    Agent("docs", "Docs", "Answers questions about the PDFs attached to this conversation, citing their pages: "
          "summaries, facts, figures and explanations from those documents.", document_agent.reply,
          context=document_agent.router_context),
    Agent("analyst", "Data", "Answers questions about uploaded CSV and Excel data using grouped numeric calculations.",
          datasets.reply, context=datasets.router_context),
    Agent("deep", "Deep", "Plans a multi-step goal across the other agents and the shopping research team, runs it "
          "after you confirm the plan, and posts the answer here.", deep_agent.reply, routable=False),
]}


def route(content: str, requested: str, history: Sequence[BaseMessage] = (), previous: str | None = None,
          chat_id=None) -> str:
    """The agent the user picked, else the only agent available for this chat, else the model's pick. A failed routing call falls back to chat
    rather than failing the message. The last two turns and the agent that wrote the last reply go along, so a
    follow-up ("and in Delhi?") stays with its agent."""
    if requested != "auto":
        return requested
    contexts = {i: a.context(chat_id) if a.context else "" for i, a in AGENTS.items()}
    candidates = {i: a for i, a in AGENTS.items() if a.routable and contexts[i] is not None}
    if len(candidates) == 1:
        return next(iter(candidates))
    choice = create_model("Route", agent=(Literal[tuple(candidates)], ...))
    agents = "\n".join(f"- `{a.id}`: {a.description} {contexts[i]}".rstrip() for i, a in candidates.items())
    speaker = {"human": "User", "ai": f"Assistant ({previous or 'chat'} agent)"}
    earlier = "\n".join(f"{speaker[m.type]}: {m.content[:300]}" for m in history[-2:])
    try:
        return ask_llm(choice, prompt("router").replace("{agents}", agents),
                       (f"Earlier in the conversation:\n{earlier}\n\n" if earlier else "") + f"Message:\n{content}").agent
    except Exception:
        log.exception("routing failed; using chat")
        return "chat"
