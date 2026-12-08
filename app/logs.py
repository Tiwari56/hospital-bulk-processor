"""JSON logs on stdout, one object per line, each tagged with the request ID.

Render (and most log tools) index JSON fields, so `batch_id`, `status` or `duration_ms` can be
searched directly. Fields passed with `extra={...}` become top-level keys.
"""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

# Set per request by the middleware. asyncio copies context into tasks, so a background job
# started by a request logs with that request's ID too.
request_id: ContextVar[str | None] = ContextVar("request_id", default=None)

_STANDARD_FIELDS = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {
    "message",
    "color_message",  # uvicorn's copy of the message with terminal colour codes
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if (rid := request_id.get()) is not None:
            entry["request_id"] = rid
        entry.update({k: v for k, v in vars(record).items() if k not in _STANDARD_FIELDS})
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def configure_logging(level: str) -> None:
    """Send all logs, uvicorn's included, through one JSON handler on stdout."""
    root = logging.getLogger()
    if not any(isinstance(h.formatter, JsonFormatter) for h in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").disabled = True  # the request middleware logs requests
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per upstream call is noise
