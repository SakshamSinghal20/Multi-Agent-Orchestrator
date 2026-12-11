"""Logs as one JSON object per line, carrying the ids that tie a line to what the reader saw.

`request_id` is the X-Request-ID of the API request being served, `run_id` the run a worker is driving (its research
session, see runtime.py), and `chat_id` / `message_id` come from `extra=` where a chat reply fails. In production the
lines go to the host's journal (compose.prod.yaml), so they outlive the containers.
"""
import json
import logging
import sys
from contextvars import ContextVar

from app import runtime

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
IDS = ("request_id", "run_id", "chat_id", "message_id")


class JsonFormatter(logging.Formatter):
    def format(self, record):
        session = runtime.current_session()
        line = {"time": self.formatTime(record), "level": record.levelname, "logger": record.name,
                "message": record.getMessage(), "request_id": request_id.get(),
                "run_id": session.run_id if session else None}
        line.update({key: getattr(record, key) for key in IDS if getattr(record, key, None)})
        if record.exc_info:
            line["error"] = self.formatException(record.exc_info)
        return json.dumps({k: v for k, v in line.items() if v is not None}, ensure_ascii=False, default=str)


def setup():
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):  # uvicorn set up its own handlers before importing us
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
