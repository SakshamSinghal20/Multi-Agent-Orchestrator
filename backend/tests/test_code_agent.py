"""The Code agent: its tools, the tool loop with a scripted model, and the workspace's HTTP routes."""
import io
import json
import uuid
import zipfile

import pytest
from langchain_core.messages import AIMessageChunk, ToolMessage

from app.assistant import code_agent
from app.assistant.workspace import Workspace
from app.llm import RateLimited
from conftest import events


@pytest.fixture
def workspace():
    w = Workspace(uuid.uuid4())
    yield w
    w.delete()


def test_tools_report_errors_to_the_model(workspace):
    workspace.write("a.py", "x = 1\nx = 1\ny = 2\n")
    result, step = code_agent.run_tool(workspace, "edit_file", {"path": "a.py", "old": "x = 1", "new": "x = 3"})
    assert result == "Error: `old` occurs 2 times in the file; it must occur exactly once. The file holds:\nx = 1\nx = 1\ny = 2\n"
    assert not step["ok"] and step["detail"] == "`old` occurs 2 times in the file; it must occur exactly once"
    result, step = code_agent.run_tool(workspace, "edit_file", {"path": "a.py", "old": "\ty = 2", "new": "y = 4"})
    assert result.startswith("Error: `old` occurs 0 times") and result.endswith("The file holds:\nx = 1\nx = 1\ny = 2\n")
    assert code_agent.run_tool(workspace, "edit_file", {"path": "a.py", "old": "y = 2", "new": "y = 5"})[0] == "Edited a.py."
    assert workspace.read("a.py") == b"x = 1\nx = 1\ny = 5\n"
    assert code_agent.run_tool(workspace, "read_file", {"path": "../secret"})[0].startswith("Error: not a workspace path")
    assert code_agent.run_tool(workspace, "read_file", {"path": "nope.py"})[0] == "Error: no file nope.py"
    assert code_agent.run_tool(workspace, "write_file", {"path": "b.py"})[0] == "Error: missing argument 'content'"
    assert code_agent.run_tool(workspace, "format_disk", {})[0] == "Error: there is no tool called format_disk"
    assert code_agent.run_tool(workspace, "list_files", {})[0] == "a.py (18 bytes)"
    workspace.write("pkg/deep/mod.py", "")
    assert code_agent.run_tool(workspace, "delete_file", {"path": "pkg/deep/mod.py"})[0] == "Deleted pkg/deep/mod.py."
    assert not (workspace.root / "pkg").exists()  # emptied folders go too
    assert code_agent.run_tool(workspace, "delete_file", {"path": "pkg"})[0] == "Error: no file pkg"


def call(name, args, id_):
    return AIMessageChunk(content="", tool_call_chunks=[{"name": name, "args": json.dumps(args), "id": id_, "index": 0}])


@pytest.fixture
def turns(monkeypatch):
    """Scripted model turns for the tool loop; records the messages and tools each turn was given."""
    seen = {"turns": [], "calls": []}

    def stream(messages, tools=()):
        seen["calls"].append((list(messages), tools))
        for chunk in seen["turns"].pop(0):
            yield "groq:test", chunk
    monkeypatch.setattr(code_agent, "stream_chunks", stream)
    monkeypatch.setattr(Workspace, "run", lambda self, command: (0, "Hello, world\n"))
    return seen


def test_the_tool_loop_writes_runs_and_answers(people, model, turns):
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    source = "print('Hello, world')\n" * 20
    turns["turns"] = [
        [AIMessageChunk(content="I'll write it."), call("write_file", {"path": "hello.py", "content": source}, "c1")],
        [call("run_command", {"command": "python3 hello.py"}, "c2")],
        [AIMessageChunk(content="Done: "), AIMessageChunk(content="it prints Hello, world.")],
    ]
    got = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "hello world in python", "agent": "code"}))
    assert [n for n, _ in got] == ["start", "token", "status", "activity", "status", "activity", "token", "token", "token", "done"]
    assert got[2][1]["text"] == "Writing hello.py" and got[4][1]["text"] == "Running python3 hello.py"
    saved = got[-1][1]["message"]
    assert saved["content"] == "I'll write it.\n\nDone: it prints Hello, world."
    assert saved["activity"] == [
        {"tool": "write_file", "target": "hello.py", "ok": True, "detail": "21 lines"},
        {"tool": "run_command", "target": "python3 hello.py", "ok": True, "detail": "Hello, world\n", "exit": 0}]
    assert Workspace(chat["id"]).read("hello.py").decode() == source
    sent, tools = turns["calls"][2]
    assert tools == code_agent.TOOLS and isinstance(sent[-1], ToolMessage) and sent[-1].content == "Exit code 0.\nHello, world\n"
    written = sent[-4].tool_calls[0]["args"]
    assert written == {"path": "hello.py", "content": f"(saved; {len(source)} characters)"}  # not resent in full
    assert "- hello.py" not in turns["calls"][0][0][0].content  # the workspace listing in the prompt starts empty

    turns["turns"] = [[AIMessageChunk(content="It's there.")]]
    alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "is it saved?", "agent": "code"})
    assert "- hello.py (440 bytes)" in turns["calls"][-1][0][0].content  # later messages see the files


def test_the_tool_loop_stops_after_max_rounds_and_survives_bad_calls(people, model, turns, monkeypatch):
    monkeypatch.setattr(code_agent, "MAX_ROUNDS", 2)
    alice = people[0]
    chat = alice.post("/api/v1/chats").json()
    bad = AIMessageChunk(content="", tool_call_chunks=[{"name": "write_file", "args": "{not json", "id": "b1", "index": 0}])
    turns["turns"] = [[bad], [call("list_files", {}, "c2")], [AIMessageChunk(content="Ran out of steps.")]]
    got = events(alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "loop", "agent": "code"}))
    activity = [d for n, d in got if n == "activity"]
    # Streamed arguments are parsed leniently, so broken JSON arrives as a call missing its arguments.
    assert activity[0] == {"tool": "write_file", "target": "", "ok": False, "detail": "missing argument 'path'"}
    assert turns["calls"][1][0][-1].content == "Error: missing argument 'path'"
    last_messages, last_tools = turns["calls"][2]
    assert last_tools == () and "used all your tool calls" in last_messages[-1].content
    assert got[-1][1]["message"]["content"] == "Ran out of steps."


def test_the_tool_loop_waits_out_a_rate_limit(people, model, turns, monkeypatch):
    slept = []
    monkeypatch.setattr(code_agent.time, "sleep", slept.append)
    original = code_agent.stream_chunks

    def limited_once(messages, tools=()):
        if not slept:
            raise RateLimited(12)
        yield from original(messages, tools)
    monkeypatch.setattr(code_agent, "stream_chunks", limited_once)
    turns["turns"] = [[AIMessageChunk(content="Done.")]]
    chat = people[0].post("/api/v1/chats").json()
    got = events(people[0].post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "x", "agent": "code"}))
    assert ("status", {"text": "Waiting 12s for the model's rate limit"}) in got and slept == [13]
    assert got[-1][1]["message"]["content"] == "Done."

    monkeypatch.setattr(code_agent, "stream_chunks", lambda *a, **k: (_ for _ in ()).throw(RateLimited(3600)))
    got = events(people[0].post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "y", "agent": "code"}))
    assert got[-1][1]["error"] == "The model is rate-limited right now. Try again in a minute."  # a daily limit isn't waited out


def test_file_api_is_private_downloads_and_is_deleted_with_the_chat(people):
    alice, bob = people
    chat = alice.post("/api/v1/chats", json={"title": "My Game!"}).json()
    base = f"/api/v1/chats/{chat['id']}"
    assert alice.get(f"{base}/files").json() == [] and alice.get(f"{base}/workspace.zip").status_code == 404
    workspace = Workspace(chat["id"])
    workspace.write("src/game.js", "let score = 0;\n")
    (workspace.root / "logo.png").write_bytes(b"\x89PNG\x00\xff")
    assert alice.get(f"{base}/files").json() == [{"path": "logo.png", "size": 6}, {"path": "src/game.js", "size": 15}]
    assert alice.get(f"{base}/files/src/game.js").json() == {"path": "src/game.js", "size": 15, "content": "let score = 0;\n"}
    assert alice.get(f"{base}/files/logo.png").json()["content"] is None
    assert alice.get(f"{base}/files/..%2F..%2Fsecret").status_code == 404
    zipped = alice.get(f"{base}/workspace.zip")
    assert zipped.headers["content-disposition"] == 'attachment; filename="my-game.zip"'
    assert sorted(zipfile.ZipFile(io.BytesIO(zipped.content)).namelist()) == ["logo.png", "src/game.js"]
    for path in ("files", "files/src/game.js", "workspace.zip"):
        assert bob.get(f"{base}/{path}").status_code == 404
    alice.delete(base)
    assert not workspace.root.exists()
