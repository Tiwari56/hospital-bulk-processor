import logging
import time
from collections.abc import Awaitable, Callable
from uuid import uuid4

from fastapi import Request, Response

from app.logs import request_id

logger = logging.getLogger("app.request")

MAX_REQUEST_ID_LENGTH = 64
QUIET_PATHS = {"/health"}  # Render polls it; logged at DEBUG only


async def log_requests(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Give every request an ID (the caller's X-Request-ID, or a new one), return it in the
    response, and log one line per request with its status and duration."""
    rid = request.headers.get("x-request-id", "")[:MAX_REQUEST_ID_LENGTH] or uuid4().hex
    token = request_id.set(rid)
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = rid
        return response
    finally:
        logger.log(
            logging.DEBUG if request.url.path in QUIET_PATHS else logging.INFO,
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": status,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        request_id.reset(token)
