"""The assistant: the chat workspace at /, where each message goes to one agent.

A message's path (chats.py): it is saved, the router picks an agent unless the user did (registry.py), the agent's
reply streams back as Server-Sent Events, and the reply is saved with its sources and steps.

    base.py           what every agent shares: the reply shape, Event, ReplyError
    registry.py       the list of agents and the router that picks one
    chat_agent.py     answers from the model's own knowledge
    search_agent.py   answers from the web with numbered citations
    code_agent.py     writes and runs code in a loop with tools
    workspace.py      the code agent's files and the Docker sandbox that runs commands
    chats.py          HTTP: conversations, messages and the streamed reply
    files.py          HTTP: the code agent's workspace files

The model chain every agent calls is app/llm.py. The shopping research pipeline at /research (app/graph.py,
app/agents.py, app/tools.py) is separate and older.
"""
from fastapi import APIRouter

from app.assistant import chats, files

router = APIRouter()
router.include_router(chats.router)
router.include_router(files.router)
