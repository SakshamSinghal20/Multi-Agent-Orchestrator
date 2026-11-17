"""The Code agent: writes, runs and fixes code in a workspace kept per conversation.

A workspace is a folder on the API's disk, WORKSPACES_DIR/<chat id>/, holding only regular files that the agent wrote
or that a sandbox run produced. Commands run in a throwaway Docker container (infra/sandbox) with no network, no
capabilities, a read-only root, size-limited tmpfs for /workspace and /tmp, CPU, memory and process limits, and a
time limit. The workspace goes in and comes back as a tar stream rather than a bind mount, so nothing a command does
(symlinks to host paths, device files, a disk-filling loop) reaches the host: only regular files within the limits.
"""
import io
import logging
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from datetime import date
from pathlib import Path, PurePosixPath

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agents import Event, RateLimited, prompt, stream_chunks

log = logging.getLogger(__name__)
WORKSPACES = Path(os.environ.get("WORKSPACES_DIR") or Path(__file__).resolve().parents[2] / "data" / "workspaces")
SANDBOX_IMAGE = os.environ.get("SANDBOX_IMAGE", "orchestrator-sandbox")
RUN_SECONDS = 60
MAX_WRITE_CHARS = 200_000  # one file the model writes
MAX_FILE_BYTES = 5_000_000  # one file a run produces; bigger ones (build output) are left behind
MAX_WORKSPACE_BYTES = 50_000_000  # the sandbox's /workspace tmpfs is 64 MB
MAX_FILES = 500
MAX_OUTPUT_BYTES = MAX_WORKSPACE_BYTES + 10_000_000  # a run's whole output archive, read into memory
READ_CHARS = 8_000  # what read_file shows the model; Groq's free tier allows 8k tokens a minute
OUTPUT_CHARS = 3_000  # the end of a command's output, for the model
MAX_ROUNDS = 12  # model turns that may call tools before it must answer
# A tool loop resends its context every round and soon passes a free tier's tokens-per-minute limit. Waiting it out
# is slower but finishes the work; a wait longer than this means the daily limit, which won't clear soon.
MAX_RATE_WAIT = 65
CACHE_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache"}  # not kept from a run


# ponytail: per-process locks; with several API processes a run and a write in two of them could still race.
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def workspace_lock(root: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(str(root), threading.Lock())


class SandboxUnavailable(Exception):
    pass


def clean_path(path: str) -> str:
    """A workspace-relative POSIX path, or ValueError. Models often write /workspace/x, so that prefix is dropped."""
    path = path.strip().replace("\\", "/").removeprefix("/workspace/")
    parts = [p for p in PurePosixPath(path).parts if p not in ("", ".")]
    if (not parts or path.startswith("/") or ".." in parts or "\0" in path or len(parts) > 20
            or any(len(p) > 255 for p in parts)):
        raise ValueError(f"not a workspace path: {path!r}")
    return "/".join(parts)


class Workspace:
    def __init__(self, chat_id):
        self.root = WORKSPACES / str(chat_id)
        self.lock = workspace_lock(self.root)  # runs swap the folder, so changes to it take turns

    def _file(self, path: str) -> Path:
        full = self.root / clean_path(path)
        if full.is_symlink() or not full.resolve().is_relative_to(self.root.resolve()):
            raise ValueError(f"not a workspace path: {path!r}")
        return full

    def files(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        found = []
        for folder, dirs, names in os.walk(self.root):  # os.walk doesn't follow symlinked folders
            for name in names:
                full = Path(folder) / name
                if full.is_file() and not full.is_symlink():
                    found.append({"path": full.relative_to(self.root).as_posix(), "size": full.stat().st_size})
        return sorted(found, key=lambda f: f["path"])

    def read(self, path: str) -> bytes:
        full = self._file(path)
        if not full.is_file():
            raise FileNotFoundError(f"no file {clean_path(path)}")
        return full.read_bytes()

    def write(self, path: str, content: str):
        if len(content) > MAX_WRITE_CHARS:
            raise ValueError(f"file is over {MAX_WRITE_CHARS} characters")
        files = self.files()
        if len(files) >= MAX_FILES and clean_path(path) not in {f["path"] for f in files}:
            raise ValueError(f"the workspace already has {MAX_FILES} files")
        if sum(f["size"] for f in files) + len(content.encode()) > MAX_WORKSPACE_BYTES:
            raise ValueError("the workspace is full")
        with self.lock:
            full = self._file(path)
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content, encoding="utf-8")

    def remove(self, path: str):
        with self.lock:
            full = self._file(path)
            if not full.is_file():
                raise FileNotFoundError(f"no file {clean_path(path)}")
            full.unlink()
            for folder in full.parents:  # folders left empty go too
                if folder == self.root or any(folder.iterdir()):
                    break
                folder.rmdir()

    def delete(self):
        with self.lock:
            shutil.rmtree(self.root, ignore_errors=True)

    def archive(self) -> bytes:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            for f in self.files():
                tar.add(self.root / f["path"], arcname=f["path"], recursive=False)
        return buffer.getvalue()

    def run(self, command: str) -> tuple[int, str]:
        """Runs `command` in /workspace in a fresh sandbox and keeps the files it leaves. Returns the exit code (124 or
        137 when a limit killed it) and the end of its combined output."""
        with self.lock:
            return self._run(command)

    def _run(self, command: str) -> tuple[int, str]:
        name = f"sandbox-{uuid.uuid4().hex[:12]}"
        # Only files whose size (as reported, so a sparse 10 GB file counts as 10 GB) fits MAX_FILE_BYTES go back.
        script = ("tar -xf - -C /workspace && cd /workspace && "
                  f'timeout -s KILL {RUN_SECONDS} sh -c "$CMD" </dev/null >/tmp/.out 2>&1; echo $? >/tmp/.code; '
                  "tail -c 8000 /tmp/.out >/tmp/.tail; cd / && "
                  f"find workspace -type f -size -{MAX_FILE_BYTES // 1024 + 1}k -print0 >/tmp/.list; "
                  "tar -cf - --null -T /tmp/.list tmp/.tail tmp/.code 2>/dev/null")
        args = ["docker", "run", "-i", "--rm", "--name", name, "--network", "none", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--pids-limit", "128", "--memory", "512m",
                "--memory-swap", "512m", "--cpus", "1", "--read-only", "--user", "1000:1000",
                "--tmpfs", "/workspace:rw,exec,size=64m,uid=1000,gid=1000,mode=0755",
                "--tmpfs", "/tmp:rw,exec,size=64m,uid=1000,gid=1000,mode=1777",
                "-e", f"CMD={command}", SANDBOX_IMAGE, "sh", "-c", script]
        data, error = self._stream(name, args)
        if not data:
            raise SandboxUnavailable(error or "the sandbox didn't start")
        return self._unpack(data)

    def _stream(self, name: str, args: list[str]) -> tuple[bytes, str]:
        """Runs the container and reads its output archive as it arrives, killing it past MAX_OUTPUT_BYTES or
        RUN_SECONDS + 30, so a run can't make the API hold more than that in memory or wait forever."""
        def kill():
            subprocess.run(["docker", "kill", name], capture_output=True, timeout=30)
            proc.kill()
        try:
            errors = tempfile.TemporaryFile()  # a file, so a chatty stderr can't fill a pipe and stall the run
            proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors)
        except FileNotFoundError:
            raise SandboxUnavailable("Docker isn't installed where the API runs")
        watchdog = threading.Timer(RUN_SECONDS + 30, kill)
        watchdog.start()
        try:
            try:
                proc.stdin.write(self.archive())
                proc.stdin.close()
            except BrokenPipeError:  # the container never started; its error is in stderr
                pass
            data = bytearray()
            while chunk := proc.stdout.read(1 << 16):
                data += chunk
                if len(data) > MAX_OUTPUT_BYTES:
                    kill()
                    raise SandboxUnavailable(f"the run left over {MAX_OUTPUT_BYTES // 1_000_000} MB of files; "
                                             "nothing was kept")
            proc.wait()
            if not watchdog.is_alive():
                raise SandboxUnavailable(f"the sandbox was stopped after {RUN_SECONDS + 30} seconds; nothing was kept")
            errors.seek(0)
            return bytes(data), errors.read(4000).decode(errors="replace").strip()[-500:]
        finally:
            watchdog.cancel()
            errors.close()

    def _unpack(self, data: bytes) -> tuple[int, str]:
        """Replaces the workspace with the regular files in the run's output archive that fit the limits."""
        output, code, total, count, skipped = "", -1, 0, 0, []
        staging = self.root.with_name(f"{self.root.name}.new-{uuid.uuid4().hex[:8]}")
        staging.mkdir(parents=True)
        try:
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                for member in tar:
                    if member.name == "tmp/.tail" and member.isreg():
                        output = tar.extractfile(member).read().decode("utf-8", errors="replace")
                    elif member.name == "tmp/.code" and member.isreg():
                        code = int(tar.extractfile(member).read().strip() or -1)
                    elif member.isreg() and member.name.startswith("workspace/"):
                        try:
                            path = clean_path(member.name.removeprefix("workspace/"))
                        except ValueError:
                            continue
                        if CACHE_DIRS & set(path.split("/")):
                            continue
                        if member.size > MAX_FILE_BYTES or total + member.size > MAX_WORKSPACE_BYTES or count >= MAX_FILES:
                            skipped.append(path)
                            continue
                        target = staging / path
                        try:
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_bytes(tar.extractfile(member).read())
                        except OSError:
                            skipped.append(path)
                            continue
                        total, count = total + member.size, count + 1
        except (tarfile.TarError, ValueError):
            shutil.rmtree(staging, ignore_errors=True)
            raise SandboxUnavailable("the sandbox returned unreadable output")
        old = self.root.with_name(f"{self.root.name}.old-{uuid.uuid4().hex[:8]}")
        if self.root.exists():
            self.root.rename(old)
        staging.rename(self.root)
        shutil.rmtree(old, ignore_errors=True)
        if skipped:
            output += f"\n(not kept, over the size limits: {', '.join(skipped[:10])})"
        return code, output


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
            text = workspace.read(args["path"]).decode("utf-8", errors="replace")
            result = text if len(text) <= READ_CHARS else f"{text[:READ_CHARS]}\n… ({len(text) - READ_CHARS} more characters)"
        elif name == "write_file":
            workspace.write(args["path"], args["content"])
            lines = args["content"].count("\n") + 1
            result, step["detail"] = f"Wrote {clean_path(args['path'])} ({lines} lines).", f"{lines} lines"
        elif name == "edit_file":
            text = workspace.read(args["path"]).decode("utf-8")
            found = text.count(args["old"]) if args["old"] else 0
            if found != 1:
                raise ValueError(f"`old` occurs {found} times in the file; it must occur exactly once")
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


def coding_reply(history, content, chat_id):
    """The tool loop: the model works with the tools until it answers without calling one (or runs out of rounds),
    and its text streams as it goes. Each tool call reaches the reader as a `status` then an `activity` event."""
    workspace = Workspace(chat_id)
    files = "\n".join(f"- {f['path']} ({f['size']} bytes)" for f in workspace.files()[:100]) or "(nothing yet)"
    system = prompt("coding").replace("{files}", files).replace("{today}", date.today().strftime("%A, %d %B %Y"))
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
