"""The Code agent: workspace paths and limits, unpacking a sandbox run, the tools, the tool loop and the file API.
The sandbox itself is faked except in the last test, which runs only where the sandbox image is built."""
import io
import json
import shutil
import subprocess
import tarfile
import uuid
import zipfile

import pytest
from langchain_core.messages import AIMessageChunk, ToolMessage

from app import chats, coding
from test_chats import events, model, people  # noqa: F401  (fixtures)


@pytest.fixture
def workspace():
    w = coding.Workspace(uuid.uuid4())
    yield w
    w.delete()


def tar_of(entries):
    """A sandbox's output archive from (name, bytes | "symlink:<target>") pairs."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            if isinstance(data, str):
                info.type, info.linkname = tarfile.SYMTYPE, data.removeprefix("symlink:")
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@pytest.mark.parametrize("path,expected", [("app.py", "app.py"), ("./src//main.py", "src/main.py"),
                                           ("/workspace/web/index.html", "web/index.html")])
def test_clean_path_keeps_workspace_paths(path, expected):
    assert coding.clean_path(path) == expected


@pytest.mark.parametrize("path", ["", "../x", "src/../../x", "/etc/passwd", "a\0b", "/".join(["d"] * 21)])
def test_clean_path_refuses_escapes(path):
    with pytest.raises(ValueError):
        coding.clean_path(path)


def test_workspace_files_read_write_and_limits(workspace, monkeypatch):
    workspace.write("src/app.py", "print('hi')\n")
    assert workspace.files() == [{"path": "src/app.py", "size": 12}]
    assert workspace.read("/workspace/src/app.py") == b"print('hi')\n"
    (workspace.root / "link").symlink_to("/etc/passwd")
    with pytest.raises(ValueError):
        workspace.read("link")  # a symlink on the host is never followed
    assert [f["path"] for f in workspace.files()] == ["src/app.py"]
    with pytest.raises(ValueError, match="over"):
        workspace.write("big.txt", "x" * (coding.MAX_WRITE_CHARS + 1))
    monkeypatch.setattr(coding, "MAX_FILES", 1)
    with pytest.raises(ValueError, match="already has 1 files"):
        workspace.write("second.py", "")
    workspace.write("src/app.py", "replaced\n")  # replacing a file isn't a new one


def test_unpack_keeps_only_regular_files_within_limits(workspace, monkeypatch):
    workspace.write("old.txt", "deleted by the command\n")
    monkeypatch.setattr(coding, "MAX_FILE_BYTES", 10)
    code, output = workspace._unpack(tar_of([
        ("tmp/.tail", b"all good\n"), ("tmp/.code", b"0\n"),
        ("workspace/main.py", b"print(1)\n"), ("workspace/pkg/mod.py", b"x = 1\n"),
        ("workspace/leak", "symlink:/etc/passwd"), ("workspace/../../escape.txt", b"no"),
        ("workspace/huge.bin", b"x" * 11), ("elsewhere/file", b"no"),
        ("workspace/.pytest_cache/v/cache/nodeids", b"[]"), ("workspace/pkg/__pycache__/mod.pyc", b"\0"),
    ]))
    assert (code, [f["path"] for f in workspace.files()]) == (0, ["main.py", "pkg/mod.py"])
    assert output.startswith("all good\n") and "not kept, over the size limits: huge.bin" in output
    assert not (workspace.root.parent.parent / "escape.txt").exists()
    assert not list(workspace.root.parent.glob(f"{workspace.root.name}.*"))  # staging and old copies are gone


def test_run_reports_a_missing_sandbox(workspace, monkeypatch):
    def no_docker(*a, **k):
        raise FileNotFoundError("docker")
    monkeypatch.setattr(coding.subprocess, "Popen", no_docker)
    result, step = coding.run_tool(workspace, "run_command", {"command": "ls"})
    assert result.startswith("The sandbox isn't available") and step["ok"] is False
    monkeypatch.setattr(coding.subprocess, "Popen", lambda *a, **k: no_docker())
    assert "Docker isn't installed" in coding.run_tool(workspace, "run_command", {"command": "ls"})[0]


def test_tools_report_errors_to_the_model(workspace):
    workspace.write("a.py", "x = 1\nx = 1\ny = 2\n")
    result, step = coding.run_tool(workspace, "edit_file", {"path": "a.py", "old": "x = 1", "new": "x = 3"})
    assert result == "Error: `old` occurs 2 times in the file; it must occur exactly once" and not step["ok"]
    assert coding.run_tool(workspace, "edit_file", {"path": "a.py", "old": "y = 2", "new": "y = 5"})[0] == "Edited a.py."
    assert workspace.read("a.py") == b"x = 1\nx = 1\ny = 5\n"
    assert coding.run_tool(workspace, "read_file", {"path": "../secret"})[0].startswith("Error: not a workspace path")
    assert coding.run_tool(workspace, "read_file", {"path": "nope.py"})[0] == "Error: no file nope.py"
    assert coding.run_tool(workspace, "write_file", {"path": "b.py"})[0] == "Error: missing argument 'content'"
    assert coding.run_tool(workspace, "format_disk", {})[0] == "Error: there is no tool called format_disk"
    assert coding.run_tool(workspace, "list_files", {})[0] == "a.py (18 bytes)"
    workspace.write("pkg/deep/mod.py", "")
    assert coding.run_tool(workspace, "delete_file", {"path": "pkg/deep/mod.py"})[0] == "Deleted pkg/deep/mod.py."
    assert not (workspace.root / "pkg").exists()  # emptied folders go too
    assert coding.run_tool(workspace, "delete_file", {"path": "pkg"})[0] == "Error: no file pkg"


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
    monkeypatch.setattr(coding, "stream_chunks", stream)
    monkeypatch.setattr(coding.Workspace, "run", lambda self, command: (0, "Hello, world\n"))
    return seen


def test_the_tool_loop_writes_runs_and_answers(people, model, turns):  # noqa: F811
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
    assert coding.Workspace(chat["id"]).read("hello.py").decode() == source
    sent, tools = turns["calls"][2]
    assert tools == coding.TOOLS and isinstance(sent[-1], ToolMessage) and sent[-1].content == "Exit code 0.\nHello, world\n"
    written = sent[-4].tool_calls[0]["args"]
    assert written == {"path": "hello.py", "content": f"(saved; {len(source)} characters)"}  # not resent in full
    assert "- hello.py" not in turns["calls"][0][0][0].content  # the workspace listing in the prompt starts empty

    turns["turns"] = [[AIMessageChunk(content="It's there.")]]
    alice.post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "is it saved?", "agent": "code"})
    assert "- hello.py (440 bytes)" in turns["calls"][-1][0][0].content  # later messages see the files


def test_the_tool_loop_stops_after_max_rounds_and_survives_bad_calls(people, model, turns, monkeypatch):  # noqa: F811
    monkeypatch.setattr(coding, "MAX_ROUNDS", 2)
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


def test_file_api_is_private_downloads_and_is_deleted_with_the_chat(people):  # noqa: F811
    alice, bob = people
    chat = alice.post("/api/v1/chats", json={"title": "My Game!"}).json()
    base = f"/api/v1/chats/{chat['id']}"
    assert alice.get(f"{base}/files").json() == [] and alice.get(f"{base}/workspace.zip").status_code == 404
    workspace = coding.Workspace(chat["id"])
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


@pytest.mark.skipif(not shutil.which("docker") or subprocess.run(
    ["docker", "image", "inspect", coding.SANDBOX_IMAGE], capture_output=True).returncode != 0,
    reason="the sandbox image isn't built")
def test_the_real_sandbox_runs_code_without_network_or_host_links(workspace):
    workspace.write("main.py", "print(sum(range(10)))\n")
    assert workspace.run("python3 main.py && ln -s /etc/passwd leak") == (0, "45\n")
    assert [f["path"] for f in workspace.files()] == ["main.py"]
    code, output = workspace.run("python3 -c \"import socket; socket.create_connection(('1.1.1.1', 53), 3)\"")
    assert code != 0 and "Network is unreachable" in output
    # A sparse file claims gigabytes without using the disk; it must not come back or fill the API's memory.
    assert workspace.run("truncate -s 10G sparse.bin && truncate -s 4M small.bin")[0] == 0
    assert sorted(f["path"] for f in workspace.files()) == ["main.py", "small.bin"]


def test_a_missing_image_is_reported(workspace, monkeypatch):
    if not shutil.which("docker"):
        pytest.skip("docker isn't installed")
    monkeypatch.setattr(coding, "SANDBOX_IMAGE", "orchestrator-sandbox-that-does-not-exist")
    result, step = coding.run_tool(workspace, "run_command", {"command": "ls"})
    assert result.startswith("The sandbox isn't available") and "orchestrator-sandbox-that-does-not-exist" in result


def test_output_over_the_cap_is_refused(workspace, monkeypatch):
    if subprocess.run(["docker", "image", "inspect", coding.SANDBOX_IMAGE], capture_output=True).returncode:
        pytest.skip("the sandbox image isn't built")
    workspace.write("keep.py", "")
    monkeypatch.setattr(coding, "MAX_OUTPUT_BYTES", 3_000_000)
    result, step = coding.run_tool(workspace, "run_command", {"command": "head -c 4000000 /dev/urandom > big.bin"})
    assert "nothing was kept" in result and [f["path"] for f in workspace.files()] == ["keep.py"]


def test_the_tool_loop_waits_out_a_rate_limit(people, model, turns, monkeypatch):  # noqa: F811
    from app.agents import RateLimited
    slept = []
    monkeypatch.setattr(coding.time, "sleep", slept.append)
    original = coding.stream_chunks

    def limited_once(messages, tools=()):
        if not slept:
            raise RateLimited(12)
        yield from original(messages, tools)
    monkeypatch.setattr(coding, "stream_chunks", limited_once)
    turns["turns"] = [[AIMessageChunk(content="Done.")]]
    chat = people[0].post("/api/v1/chats").json()
    got = events(people[0].post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "x", "agent": "code"}))
    assert ("status", {"text": "Waiting 12s for the model's rate limit"}) in got and slept == [13]
    assert got[-1][1]["message"]["content"] == "Done."

    monkeypatch.setattr(coding, "stream_chunks", lambda *a, **k: (_ for _ in ()).throw(RateLimited(3600)))
    got = events(people[0].post(f"/api/v1/chats/{chat['id']}/messages", json={"content": "y", "agent": "code"}))
    assert got[-1][1]["error"] == "The model is rate-limited right now. Try again in a minute."  # a daily limit isn't waited out
