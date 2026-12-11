import json
import logging
import sys

from app import logs
from app.runtime import research_session


def line(**extra):
    try:
        raise ValueError("bad step")
    except ValueError:
        record = logging.getLogger("app.test").makeRecord("app.test", logging.ERROR, __file__, 1, "run %s broke",
                                                          ("r1",), sys.exc_info(), extra=extra)
    return json.loads(logs.JsonFormatter().format(record))


def test_log_lines_are_json_with_the_ids_of_what_they_describe():
    token = logs.request_id.set("req_abc")
    try:
        with research_session("run-123"):
            got = line(chat_id="c1", message_id="m1")
    finally:
        logs.request_id.reset(token)
    assert got["message"] == "run r1 broke" and got["level"] == "ERROR" and got["logger"] == "app.test"
    assert (got["request_id"], got["run_id"], got["chat_id"], got["message_id"]) == ("req_abc", "run-123", "c1", "m1")
    assert "ValueError: bad step" in got["error"]
    assert "run_id" not in line() and "request_id" not in line()  # absent ids are left out, not null
