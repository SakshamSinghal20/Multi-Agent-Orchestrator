"""The Code agent's workspace: a chat's files, and the Docker sandbox that runs commands on them.

A workspace is a folder on the API's disk, WORKSPACES_DIR/<chat id>/, holding only regular files that the agent wrote
or that a sandbox run produced. Commands run in a throwaway Docker container (infra/sandbox) with no network, no
capabilities, a read-only root, size-limited tmpfs for /workspace and /tmp, CPU, memory and process limits, and a
time limit. The workspace goes in and comes back as a tar stream rather than a bind mount, so nothing a command does
(symlinks to host paths, device files, a disk-filling loop) reaches the host: only regular files within the limits.
"""
import io
import http.client
import logging
import os
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import uuid
from pathlib import Path, PurePosixPath

log = logging.getLogger(__name__)
WORKSPACES = Path(os.environ.get("WORKSPACES_DIR") or Path(__file__).resolve().parents[3] / "data" / "workspaces")
SANDBOX_IMAGE = os.environ.get("SANDBOX_IMAGE", "orchestrator-sandbox")
RUN_SECONDS = 60
MAX_WRITE_CHARS = 200_000  # one file the model writes
MAX_FILE_BYTES = 5_000_000  # one file a run produces; bigger ones (build output) are left behind
MAX_WORKSPACE_BYTES = 50_000_000  # the sandbox's /workspace tmpfs is 64 MB
MAX_FILES = 500
MAX_OUTPUT_BYTES = MAX_WORKSPACE_BYTES + 10_000_000  # a run's whole output archive, read into memory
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
        data = content.encode("utf-8")
        with self.lock:
            full = self._file(path)
            files = self.files()
            previous = next((f["size"] for f in files if f["path"] == clean_path(path)), None)
            if previous is None and len(files) >= MAX_FILES:
                raise ValueError(f"the workspace already has {MAX_FILES} files")
            if sum(f["size"] for f in files) - (previous or 0) + len(data) > MAX_WORKSPACE_BYTES:
                raise ValueError("the workspace is full")
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_bytes(data)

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
        broker = os.environ.get("SANDBOX_BROKER_SOCKET")
        if broker:
            data = self._remote_run(broker, command)
        else:
            data = self._docker_run(command)
        return self._unpack(data)

    def _remote_run(self, broker: str, command: str) -> bytes:
        command_bytes = command.encode()
        if not command_bytes or len(command_bytes) > 16_384:
            raise SandboxUnavailable("Command exceeds the sandbox broker limits")
        archive = self.archive()
        connection = http.client.HTTPConnection("localhost", timeout=110)
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(110)
                sock.connect(broker)
                connection.sock = sock
                connection.request("POST", "/run", command_bytes + archive,
                                   {"X-Command-Length": str(len(command_bytes))})
                response = connection.getresponse()
                if response.status != 200:
                    raise SandboxUnavailable(response.read(1024).decode(errors="replace"))
                data = response.read(MAX_OUTPUT_BYTES + 1)
                if not data or len(data) > MAX_OUTPUT_BYTES:
                    raise SandboxUnavailable("The sandbox returned an invalid archive")
                return data
        except (OSError, http.client.HTTPException) as exc:
            raise SandboxUnavailable("The sandbox broker is unavailable") from exc
        finally:
            connection.close()

    def _docker_run(self, command: str) -> bytes:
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
        return data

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
