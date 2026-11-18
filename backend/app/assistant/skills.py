"""The assistant's agents as steps the planner can use in Deep mode, next to the shopping team (tools.py).

A skill runs the same agent the chat uses (search_agent, document_agent, code_agent) and keeps what it said as the
step's result. `assistant.write` reads every step before it and writes the answer posted in the chat, renumbering the steps'
citations into one list so [n] in the answer points at the right source. `assistant.pdf`, when the goal asks for one,
prints that answer (or a shopping decision) as a PDF report that comes with the answer in the chat.
"""
import json
import re
import time
import uuid

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.assistant import code_agent, deep_agent, document_agent, documents, reports, search_agent
from app.assistant.base import Event, ReplyError, today
from app.db import ChatMessage, Run, SessionLocal
from app.llm import RateLimited, prompt, stream_chain
from app.tooling import Call, NonRetryableToolError, Tool

MAX_RATE_WAIT = 65  # a longer wait means the model's daily limit, which won't clear in time
STEP_CHARS = 3000  # what the write-up reads of each step


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=3, max_length=1000)


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str = Field(min_length=3, max_length=2000)


class WriteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instructions: str = Field(default="", max_length=1000)  # what the answer should look like, if the goal says


class PdfArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=3, max_length=120)  # the report's title, from the goal


class PdfResult(BaseModel):
    title: str
    pages: int


class Source(BaseModel):
    title: str
    url: str
    detail: str = ""


class Answer(BaseModel):
    answer: str
    sources: list[Source] = []


class CodeAnswer(BaseModel):
    answer: str
    steps: list[dict] = []  # the tool calls, as the chat shows them


def run_context(call: Call) -> dict:
    with SessionLocal() as db:
        run = db.get(Run, call.run_id)
        return dict(run.context or {}) if run else {}


def chat_of(call: Call) -> uuid.UUID:
    chat_id = run_context(call).get("chat_id")
    if not chat_id:
        raise NonRetryableToolError("This step needs the chat the run was started from")
    return uuid.UUID(chat_id)


def collect(make_reply) -> tuple[str, list[dict], list[dict]]:
    """Runs an agent's reply to the end: its text, its sources and its tool steps. A rate limit is waited out and the
    reply started again; a failure the agent explains to the user stops the run with that explanation."""
    for attempt in range(4):
        text, sources, steps = [], [], []
        try:
            for item in make_reply():
                if isinstance(item, Event):
                    if item.name == "sources":
                        sources = item.data["sources"]
                    elif item.name == "activity":
                        steps.append(item.data)
                else:
                    text.append(item[1])
            return "".join(text).strip(), sources, steps
        except RateLimited as exc:
            if attempt == 3 or exc.seconds > MAX_RATE_WAIT:
                raise
            time.sleep(exc.seconds + 1)
        except ReplyError as exc:
            raise NonRetryableToolError(str(exc))
    raise AssertionError("unreachable")


def search(args: Question, call: Call) -> Answer:
    answer, sources, _ = collect(lambda: search_agent.reply([], args.question, None))
    return Answer(answer=answer, sources=sources)


def docs(args: Question, call: Call) -> Answer:
    chat_id = chat_of(call)
    answer, sources, _ = collect(lambda: document_agent.reply([], args.question, chat_id))
    return Answer(answer=answer, sources=sources)


def code(args: Task, call: Call) -> CodeAnswer:
    chat_id = chat_of(call)
    answer, _, steps = collect(lambda: code_agent.reply([], args.task, chat_id))
    return CodeAnswer(answer=answer, steps=steps)


CITATION = re.compile(r"\[(\d{1,2})\]|【(\d{1,2})(?:†[^】]*)?】")


def findings(steps: list[dict]) -> tuple[str, list[dict]]:
    """Each step's findings as text, and all their sources in one list, with each step's [n] renumbered to it."""
    blocks, sources = [], []
    for step in steps:
        result, offset = step["result"] or {}, len(sources)
        own = result.get("sources") or []
        sources += own

        def renumber(match, own=own, offset=offset):
            n = int(match.group(1) or match.group(2))
            return f"[{n + offset}]" if 1 <= n <= len(own) else match.group(0)
        text = CITATION.sub(renumber, result["answer"]) if "answer" in result else json.dumps(result)
        blocks.append(f"### Step {step['key']}: {step['purpose']} ({step['tool']})\n{text[:STEP_CHARS]}")
    return "\n\n".join(blocks), sources


def write(args: WriteArgs, call: Call) -> Answer:
    context = run_context(call)
    with SessionLocal() as db:
        run = db.get(Run, call.run_id)
        goal = "\n\n".join([run.goal, *(run.context or {}).get("plan_feedback", [])])
    found, sources = findings(call.input.get("_steps", []))
    numbered = "\n".join(f"[{n}] {s['title']}{', ' + s['detail'] if s.get('detail') else ''}"
                         for n, s in enumerate(sources, 1)) or "(none)"
    human = (f"Goal:\n{goal}\n\n"
             + (f"The conversation before it:\n{context['conversation']}\n\n" if context.get("conversation") else "")
             + f"What the steps found:\n\n{found or '(nothing)'}\n\nSources, numbered as the steps cite them:\n{numbered}"
             + (f"\n\nHow to write it: {args.instructions}" if args.instructions else ""))
    system = prompt("deep_write").replace("{today}", today())
    answer, _, _ = collect(lambda: stream_chain([SystemMessage(system), HumanMessage(human)]))
    return Answer(answer=answer, sources=sources)


def pdf(args: PdfArgs, call: Call) -> PdfResult:
    """Prints the final answer as a PDF and keeps it for the run's chat message, so opening it is instant."""
    if written := call.input.get("assistant.write"):
        answer, sources = written["answer"], written.get("sources") or []
    elif decision := call.input.get("agent.decision"):
        answer, sources = deep_agent.shopping_answer(decision), []
    else:
        raise NonRetryableToolError("The PDF step needs the write-up (or a shopping decision) before it")
    data = reports.render(args.title, answer, sources)
    with SessionLocal() as db:
        message = db.scalar(select(ChatMessage).where(ChatMessage.run_id == call.run_id))
    if message is not None:
        reports.keep(message.chat_id, message.id, data)
    return PdfResult(title=args.title, pages=reports.page_count(data))


SKILLS: dict[str, Tool] = {tool.name: tool for tool in [
    Tool("assistant.search",
         "Web research: searches the web for one specific question and answers it with numbered sources. Use one step "
         "per distinct question.", Question, Answer, search),
    Tool("assistant.docs",
         "Reads the PDFs attached to the chat and answers one question about them, citing pages.", Question, Answer, docs),
    Tool("assistant.code",
         "Writes and runs code in the chat's workspace (any common language, no network) for a whole task, and "
         "reports what it built and what happened when it ran.", Task, CodeAnswer, code),
    Tool("assistant.write",
         "Writes the final answer for the user from what the earlier steps found, citing their sources. Always the last "
         "step of a non-shopping plan, depending on every step whose findings it uses.", WriteArgs, Answer, write),
    Tool("assistant.pdf",
         "Prints the final answer as a PDF report the user can download. Only when the goal asks for a PDF, a report "
         "or a document; then it comes right after `assistant.write` (or `agent.decision` for a shopping goal), "
         "depending on it.", PdfArgs, PdfResult, pdf),
]}


def unavailable(context: dict) -> set[str]:
    """Skills the planner can't use for this run: all of them for a run from the research page (no chat), and the
    documents skill for a chat without documents."""
    chat_id = context.get("chat_id")
    if not chat_id:
        return set(SKILLS)
    return set() if documents.listed(uuid.UUID(chat_id)) else {"assistant.docs"}
