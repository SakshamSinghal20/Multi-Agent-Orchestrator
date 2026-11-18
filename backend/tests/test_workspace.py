"""The Code agent's workspace: paths, limits, unpacking a sandbox run, and the real sandbox where its image is built."""
import io
import shutil
import subprocess
import tarfile
import uuid

import pytest

from app.assistant import code_agent
from app.assistant import workspace as workspace_module


@pytest.fixture
def workspace():
    w = workspace_module.Workspace(uuid.uuid4())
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
    assert workspace_module.clean_path(path) == expected


@pytest.mark.parametrize("path", ["", "../x", "src/../../x", "/etc/passwd", "a\0b", "/".join(["d"] * 21)])
def test_clean_path_refuses_escapes(path):
    with pytest.raises(ValueError):
        workspace_module.clean_path(path)


def test_workspace_files_read_write_and_limits(workspace, monkeypatch):
    workspace.write("src/app.py", "print('hi')\n")
    assert workspace.files() == [{"path": "src/app.py", "size": 12}]
    assert workspace.read("/workspace/src/app.py") == b"print('hi')\n"
    with pytest.raises(ValueError, match="over"):
        workspace.write("big.txt", "x" * (workspace_module.MAX_WRITE_CHARS + 1))
    monkeypatch.setattr(workspace_module, "MAX_FILES", 1)
    with pytest.raises(ValueError, match="already has 1 files"):
        workspace.write("second.py", "")
    workspace.write("src/app.py", "replaced\n")  # replacing a file isn't a new one


def test_workspace_ignores_host_symlinks(workspace, tmp_path):
    workspace.root.mkdir(parents=True)
    target = tmp_path / "outside.txt"
    target.write_bytes(b"outside")
    try:
        (workspace.root / "link").symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows account cannot create symlinks")
        raise
    with pytest.raises(ValueError):
        workspace.read("link")
    assert workspace.files() == []


def test_unpack_keeps_only_regular_files_within_limits(workspace, monkeypatch):
    workspace.write("old.txt", "deleted by the command\n")
    monkeypatch.setattr(workspace_module, "MAX_FILE_BYTES", 10)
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
    monkeypatch.setattr(workspace_module.subprocess, "Popen", no_docker)
    result, step = code_agent.run_tool(workspace, "run_command", {"command": "ls"})
    assert result.startswith("The sandbox isn't available") and step["ok"] is False
    monkeypatch.setattr(workspace_module.subprocess, "Popen", lambda *a, **k: no_docker())
    assert "Docker isn't installed" in code_agent.run_tool(workspace, "run_command", {"command": "ls"})[0]


@pytest.mark.skipif(not shutil.which("docker") or subprocess.run(
    ["docker", "image", "inspect", workspace_module.SANDBOX_IMAGE], capture_output=True).returncode != 0,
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
    monkeypatch.setattr(workspace_module, "SANDBOX_IMAGE", "orchestrator-sandbox-that-does-not-exist")
    result, step = code_agent.run_tool(workspace, "run_command", {"command": "ls"})
    assert result.startswith("The sandbox isn't available") and "orchestrator-sandbox-that-does-not-exist" in result


def test_output_over_the_cap_is_refused(workspace, monkeypatch):
    if subprocess.run(["docker", "image", "inspect", workspace_module.SANDBOX_IMAGE], capture_output=True).returncode:
        pytest.skip("the sandbox image isn't built")
    workspace.write("keep.py", "")
    monkeypatch.setattr(workspace_module, "MAX_OUTPUT_BYTES", 3_000_000)
    result, step = code_agent.run_tool(workspace, "run_command", {"command": "head -c 4000000 /dev/urandom > big.bin"})
    assert "nothing was kept" in result and [f["path"] for f in workspace.files()] == ["keep.py"]
