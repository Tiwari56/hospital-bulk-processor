import json
import logging
import sys

from app.logs import JsonFormatter, request_id


def record(**extra: object) -> logging.LogRecord:
    r = logging.LogRecord("app.test", logging.INFO, __file__, 1, "bulk %s", ("done",), None)
    for key, value in extra.items():
        setattr(r, key, value)
    return r


def test_log_line_is_json_with_extra_fields() -> None:
    line = json.loads(
        JsonFormatter().format(record(batch_id="b-1", processed=3, color_message="\x1b[1m"))
    )

    assert line["level"] == "INFO"
    assert line["logger"] == "app.test"
    assert line["message"] == "bulk done"
    assert (line["batch_id"], line["processed"]) == ("b-1", 3)
    assert line["time"].endswith("+00:00")
    assert "request_id" not in line
    assert "color_message" not in line


def test_log_line_carries_the_current_request_id() -> None:
    token = request_id.set("req-42")
    try:
        line = json.loads(JsonFormatter().format(record()))
    finally:
        request_id.reset(token)

    assert line["request_id"] == "req-42"


def test_exception_is_included() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        r = logging.LogRecord("app", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())

    line = json.loads(JsonFormatter().format(r))

    assert "ValueError: boom" in line["exception"]
