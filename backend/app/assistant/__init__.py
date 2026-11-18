"""The assistant: the chat workspace at /, where each message goes to one agent.

A message's path (chats.py): it is saved, the router picks an agent unless the user did (registry.py), the agent's
reply streams back as Server-Sent Events, and the reply is saved with its sources and steps.

    base.py           what every agent shares: the reply shape, Event, ReplyError
    registry.py       the list of agents and the router that picks one
    chat_agent.py     answers from the model's own knowledge
    search_agent.py   answers from the web with numbered citations
    code_agent.py     writes and runs code in a loop with tools
    document_agent.py answers questions about the chat's PDFs, citing pages
    deep_agent.py     Deep mode: starts a planner run from the chat and writes its outcome back
    skills.py         the agents above as steps a Deep mode plan can use, plus the final write-up
    workspace.py      the code agent's files and the Docker sandbox that runs commands
    documents.py      the docs agent's PDFs: reading, splitting, embedding and searching them
    reports.py        any reply printed as a PDF report ("Save as PDF", and Deep mode's PDF step)
    chats.py          HTTP: conversations, messages and the streamed reply
    files.py          HTTP: the code agent's workspace files and the attached documents

The model chain every agent calls is app/llm.py. Deep mode runs on the planner engine of the research pipeline
(app/graph.py plans and runs steps, app/worker.py drives runs, app/tools.py holds the shopping team's tools and adds
the skills); the research page at /research uses that engine with the shopping team only.
"""
from fastapi import APIRouter

from app.assistant import chats, files, projects

router = APIRouter()

router.include_router(projects.router)
router.include_router(chats.router)
router.include_router(files.router)
