"""The Code agent: writes, runs and fixes code, working in a loop with tools until the code runs.

Each round the model may call tools (list, read, write, edit and delete files in the chat's workspace, and run a
command in the sandbox; see workspace.py). Every call reaches the reader as a `status` event while it runs and an
`activity` event when it's done. The loop ends when the model answers without calling a tool, or after MAX_ROUNDS.
"""
import logging
import time

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.assistant.base import Event, today
from app.assistant.projects import workspace_key
from app.assistant.workspace import SandboxUnavailable, Workspace, clean_path
from app.llm import RateLimited, prompt, stream_chunks

log = logging.getLogger(__name__)
READ_CHARS = 8_000  # what read_file shows the model; Groq's free tier allows 8k tokens a minute
OUTPUT_CHARS = 3_000  # the end of a command's output, for the model
MAX_ROUNDS = 12  # model turns that may call tools before it must answer
# A tool loop resends its context every round and soon passes a free tier's tokens-per-minute limit. Waiting it out
# is slower but finishes the work; a wait longer than this means the daily limit, which won't clear soon.
MAX_RATE_WAIT = 65


# --- the tools the model calls. These stubs give bind_tools the names, arguments and descriptions; run_tool does
# the work. ---

def list_files():
    """List every file in the workspace with its size in bytes."""


def read_file(path: str):
    """Read a text file from the workspace.

    Args:
        path: Path relative to the workspace, like "src/app.py".
    """


def write_file(path: str, content: str):
    """Create a file, or replace one, with the whole content given.

    Args:
        path: Path relative to the workspace, like "src/app.py". Folders are created as needed.
        content: The complete file.
    """


def edit_file(path: str, old: str, new: str):
    """Replace one exact piece of an existing file. Cheaper than rewriting the file for a small change.

    Args:
        path: Path relative to the workspace.
        old: Text that occurs exactly once in the file, including its whitespace.
        new: The text to put in its place.
    """


def delete_file(path: str):
    """Delete a file from the workspace.

    Args:
        path: Path relative to the workspace.
    """


def run_command(command: str):
    """Run a shell command in /workspace in the sandbox and get its exit code and the end of its output.

    Args:
        command: A shell command, like "python3 main.py" or "gcc -O2 -o app app.c && ./app".
    """


TOOLS = [list_files, read_file, write_file, edit_file, delete_file, run_command]


def clip(text: str) -> str:
    return text if len(text) <= READ_CHARS else f"{text[:READ_CHARS]}\n… ({len(text) - READ_CHARS} more characters)"


def run_tool(workspace: Workspace, name: str, args: dict) -> tuple[str, dict]:
    """Runs one tool call. Returns what the model is told and the step the user sees. A failure is reported to the
    model, which can fix its call, rather than raised."""
    target = args.get("path") or args.get("command") or ""
    step = {"tool": name, "target": str(target)[:300], "ok": True, "detail": ""}
    try:
        if name == "list_files":
            files = workspace.files()
            result = "\n".join(f"{f['path']} ({f['size']} bytes)" for f in files) or "The workspace is empty."
            step["detail"] = f"{len(files)} files"
        elif name == "read_file":
            result = clip(workspace.read(args["path"]).decode("utf-8", errors="replace"))
        elif name == "write_file":
            workspace.write(args["path"], args["content"])
            lines = args["content"].count("\n") + 1
            result, step["detail"] = f"Wrote {clean_path(args['path'])} ({lines} lines).", f"{lines} lines"
        elif name == "edit_file":
            text = workspace.read(args["path"]).decode("utf-8")
            found = text.count(args["old"]) if args["old"] else 0
            if found != 1:
                # The model quotes `old` from memory (reply() drops its earlier writes from its context), and tabs
                # versus spaces is enough to miss. Showing it the file saves a read_file round before it tries again.
                problem = f"`old` occurs {found} times in the file; it must occur exactly once"
                step.update(ok=False, detail=problem)
                return f"Error: {problem}. The file holds:\n{clip(text)}", step
            workspace.write(args["path"], text.replace(args["old"], args["new"], 1))
            result = f"Edited {clean_path(args['path'])}."
        elif name == "delete_file":
            workspace.remove(args["path"])
            result = f"Deleted {clean_path(args['path'])}."
        elif name == "run_command":
            code, output = workspace.run(args["command"])
            killed = " (stopped by the time or memory limit)" if code in (124, 137) else ""
            result = f"Exit code {code}{killed}.\n{output[-OUTPUT_CHARS:]}"
            step.update(ok=code == 0, detail=output[-2000:], exit=code)
        else:
            raise ValueError(f"there is no tool called {name}")
    except SandboxUnavailable as exc:
        log.error("sandbox unavailable: %s", exc)
        result = f"The sandbox isn't available, so commands can't run right now: {exc}"
        step.update(ok=False, detail="The sandbox isn't available.")
    except (KeyError, ValueError, OSError, UnicodeDecodeError) as exc:
        message = f"missing argument {exc}" if isinstance(exc, KeyError) else str(exc)
        result = f"Error: {message}"
        step.update(ok=False, detail=message[:300])
    return result, step


STATUS = {"list_files": "Looking at the files", "read_file": "Reading {}", "write_file": "Writing {}",
          "edit_file": "Editing {}", "delete_file": "Deleting {}", "run_command": "Running {}"}


def reply(history, content, chat_id):
    """The tool loop: the model works with the tools until it answers without calling one (or runs out of rounds),
    and its text streams as it goes. Each tool call reaches the reader as a `status` then an `activity` event."""
    workspace = Workspace(workspace_key(chat_id))
    files = "\n".join(f"- {f['path']} ({f['size']} bytes)" for f in workspace.files()[:100]) or "(nothing yet)"
    system = prompt("coding").replace("{files}", files).replace("{today}", today())
    messages = [SystemMessage(system), *history, HumanMessage(content)]
    wrote = False
    for round_ in range(MAX_ROUNDS + 1):
        last = round_ == MAX_ROUNDS
        if last:
            messages.append(HumanMessage("You've used all your tool calls for this message. Reply now with what you "
                                         "did and what's left to do."))
        for attempt in range(4):
            reply, gap = None, wrote
            try:
                for model, chunk in stream_chunks(messages, () if last else TOOLS):
                    reply = chunk if reply is None else reply + chunk
                    if isinstance(chunk.content, str) and chunk.content:
                        if gap:  # text after tool calls starts a new paragraph
                            yield model, "\n\n"
                            gap = False
                        wrote = True
                        yield model, chunk.content
                break
            except RateLimited as exc:  # raised before this round produced anything, so it can start again
                if attempt == 3 or exc.seconds > MAX_RATE_WAIT:
                    raise
                yield Event("status", {"text": f"Waiting {exc.seconds:.0f}s for the model's rate limit"})
                time.sleep(exc.seconds + 1)
        if reply is None:
            return
        calls = reply.tool_calls + [{"name": c.get("name") or "unknown", "args": {}, "id": c.get("id"),
                                     "error": c.get("error")} for c in reply.invalid_tool_calls]
        messages.append(AIMessage(content=reply.content, tool_calls=reply.tool_calls,
                                  invalid_tool_calls=reply.invalid_tool_calls))
        if not calls:
            return
        for call in calls:
            if call.get("error") is not None or "id" not in call:
                result = f"Error: the arguments weren't valid JSON ({call.get('error') or 'unreadable'}). Try again."
                step = {"tool": call["name"], "target": "", "ok": False, "detail": "The call was malformed."}
            else:
                target = str(call["args"].get("path") or call["args"].get("command") or "")
                yield Event("status", {"text": STATUS.get(call["name"], "Working").format(target[:80])})
                result, step = run_tool(workspace, call["name"], call["args"])
            yield Event("activity", step)
            messages.append(ToolMessage(result, tool_call_id=call.get("id") or "call"))
        # The written content is already in the file; resending it every round would spend the token budget twice.
        for call in messages[-len(calls) - 1].tool_calls:
            if call["name"] in ("write_file", "edit_file"):
                for key in ("content", "old", "new"):
                    if isinstance(call["args"].get(key), str) and len(call["args"][key]) > 200:
                        call["args"][key] = f"(saved; {len(call['args'][key])} characters)"
