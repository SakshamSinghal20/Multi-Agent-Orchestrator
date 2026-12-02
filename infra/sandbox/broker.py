"""Host-side bridge for the existing restricted Docker sandbox."""
import importlib.util
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import UnixStreamServer
import os
import sys


module_path = Path(__file__).resolve().parents[2] / "backend/app/assistant/workspace.py"
spec = importlib.util.spec_from_file_location("orchestrator_workspace", module_path)
workspace = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workspace)


class UploadedWorkspace(workspace.Workspace):
    def __init__(self, archive):
        self.upload = archive

    def archive(self):
        return self.upload


class Handler(BaseHTTPRequestHandler):
    def address_string(self):
        return "sandbox-client"

    def do_POST(self):
        self.connection.settimeout(12)
        if self.path != "/run":
            self.send_error(404)
            return
        try:
            size = int(self.headers["Content-Length"])
            command_length = int(self.headers["X-Command-Length"])
            if not 0 < command_length <= 16_384 or not command_length < size <= workspace.MAX_OUTPUT_BYTES:
                raise ValueError
            payload = self.rfile.read(size)
            if len(payload) != size:
                raise ValueError
            command = payload[:command_length].decode()
            if "\0" in command:
                raise ValueError
        except (TypeError, ValueError, OSError):
            self.send_error(400)
            return
        try:
            result = UploadedWorkspace(payload[command_length:])._docker_run(command)
        except (workspace.SandboxUnavailable, OSError):
            self.send_error(503, "The sandbox could not execute this request")
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(result)))
        self.end_headers()
        self.wfile.write(result)


if __name__ == "__main__":
    socket_path = Path(sys.argv[1])
    socket_path.unlink(missing_ok=True)
    with UnixStreamServer(str(socket_path), Handler) as server:
        os.chown(socket_path, 0, 10001)
        socket_path.chmod(0o660)
        server.serve_forever()
