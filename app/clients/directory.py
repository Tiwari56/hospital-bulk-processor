"""Client for the given Hospital Directory API.

One instance is shared by the whole app (created in the lifespan), so every upload reuses one
connection pool and one global limit on calls in flight.

Retry policy
- Retry when the request certainly did not reach the service: connection errors, pool
  timeouts, and 429/502/503/504 from the proxy in front of it (Retry-After is honoured).
- Retry read timeouts and 500s only for idempotent calls (GET, PATCH activate, DELETE).
- Never retry a create after a read timeout or 500: the hospital may already exist. The error
  says maybe_created=True and the caller checks the batch before posting again.
- Never retry other 4xx: the request itself is wrong.
"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from datetime import datetime
from http import HTTPStatus
from typing import Any
from uuid import UUID

import httpx
from pydantic import BaseModel

from app.config import Settings
from app.services.csv_parser import HospitalRow

logger = logging.getLogger(__name__)

RETRY_STATUSES = {
    HTTPStatus.TOO_MANY_REQUESTS,
    HTTPStatus.BAD_GATEWAY,
    HTTPStatus.SERVICE_UNAVAILABLE,
    HTTPStatus.GATEWAY_TIMEOUT,
}
NOT_SENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
MAX_RETRY_AFTER_SECONDS = 10.0


class Hospital(BaseModel):
    """A hospital as the Hospital Directory API returns it."""

    id: int
    name: str
    address: str
    phone: str | None = None
    creation_batch_id: UUID | None = None
    active: bool
    created_at: datetime


class UpstreamError(Exception):
    """A call to the Hospital Directory API failed (after any retries)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        attempts: int = 1,
        maybe_created: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.attempts = attempts
        self.maybe_created = maybe_created


class DirectoryClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        max_attempts: int = 3,
        backoff_base_seconds: float = 0.5,
        max_in_flight: int = 50,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._http = http
        self._max_attempts = max_attempts
        self._backoff_base = backoff_base_seconds
        self._in_flight = asyncio.Semaphore(max_in_flight)
        self._sleep = sleep

    @classmethod
    def from_settings(cls, settings: Settings) -> "DirectoryClient":
        http = httpx.AsyncClient(
            base_url=str(settings.upstream_base_url),
            timeout=httpx.Timeout(
                settings.read_timeout_seconds, connect=settings.connect_timeout_seconds
            ),
            limits=httpx.Limits(
                max_connections=settings.global_concurrency,
                max_keepalive_connections=settings.global_concurrency,
            ),
            headers={"User-Agent": "hospital-bulk-processor/1.0"},
        )
        return cls(
            http,
            max_attempts=settings.max_attempts,
            backoff_base_seconds=settings.backoff_base_seconds,
            max_in_flight=settings.global_concurrency,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- Operations ---------------------------------------------------------------------

    async def create_hospital(self, row: HospitalRow, batch_id: UUID) -> Hospital:
        body = {
            "name": row.name,
            "address": row.address,
            "phone": row.phone,
            "creation_batch_id": str(batch_id),
        }
        response = await self._call("POST", "/hospitals/", json=body, idempotent=False)
        return Hospital.model_validate(response.json())

    async def activate_batch(self, batch_id: UUID) -> int:
        """Activate every hospital in the batch; returns how many were activated."""
        response = await self._call("PATCH", f"/hospitals/batch/{batch_id}/activate")
        return int(response.json()["activated_count"])

    async def delete_batch(self, batch_id: UUID) -> int:
        """Delete every hospital in the batch; returns how many were deleted (0 if none)."""
        response = await self._call("DELETE", f"/hospitals/batch/{batch_id}", allow_404=True)
        if response.status_code == HTTPStatus.NOT_FOUND:
            return 0
        return int(response.json()["deleted_count"])

    async def list_batch(self, batch_id: UUID) -> list[Hospital]:
        response = await self._call("GET", f"/hospitals/batch/{batch_id}", allow_404=True)
        if response.status_code == HTTPStatus.NOT_FOUND:
            return []
        return [Hospital.model_validate(item) for item in response.json()]

    # --- Transport ----------------------------------------------------------------------

    async def _call(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        idempotent: bool = True,
        allow_404: bool = False,
    ) -> httpx.Response:
        for attempt in range(1, self._max_attempts + 1):
            last_try = attempt == self._max_attempts
            try:
                async with self._in_flight:
                    response = await self._http.request(method, path, json=json)
            except NOT_SENT_ERRORS as exc:
                if last_try:
                    raise UpstreamError(_describe(exc), attempts=attempt) from exc
                await self._backoff(method, path, attempt, reason=_describe(exc))
                continue
            except httpx.TransportError as exc:  # sent, but the outcome is unknown
                if idempotent and not last_try:
                    await self._backoff(method, path, attempt, reason=_describe(exc))
                    continue
                raise UpstreamError(
                    _describe(exc), attempts=attempt, maybe_created=not idempotent
                ) from exc

            status = response.status_code
            if status < 400 or (allow_404 and status == HTTPStatus.NOT_FOUND):
                return response
            retryable = status in RETRY_STATUSES or (
                idempotent and status == HTTPStatus.INTERNAL_SERVER_ERROR
            )
            if retryable and not last_try:
                await self._backoff(
                    method, path, attempt, reason=f"HTTP {status}", retry_after=response
                )
                continue
            raise UpstreamError(
                _error_message(response),
                status_code=status,
                attempts=attempt,
                maybe_created=not idempotent and status == HTTPStatus.INTERNAL_SERVER_ERROR,
            )
        raise AssertionError("unreachable")  # pragma: no cover

    async def _backoff(
        self,
        method: str,
        path: str,
        attempt: int,
        *,
        reason: str,
        retry_after: httpx.Response | None = None,
    ) -> None:
        delay = retry_delay(attempt, self._backoff_base, retry_after)
        logger.warning(
            "upstream retry",
            extra={
                "method": method,
                "path": path,
                "attempt": attempt,
                "reason": reason,
                "delay_seconds": round(delay, 2),
            },
        )
        await self._sleep(delay)


def retry_delay(attempt: int, base: float, response: httpx.Response | None = None) -> float:
    """Exponential backoff with jitter; a Retry-After header (in seconds) wins, capped."""
    if response is not None:
        header = response.headers.get("Retry-After", "")
        if header.isdigit():
            return min(float(header), MAX_RETRY_AFTER_SECONDS)
    return base * 2.0 ** (attempt - 1) + random.uniform(0, base)  # noqa: S311 (not crypto)


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


def _error_message(response: httpx.Response) -> str:
    """Turn an upstream error body into one readable line."""
    try:
        body = response.json()
    except ValueError:
        body = None
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, list):  # FastAPI validation errors
        parts = [f"{'.'.join(map(str, d.get('loc', [])[1:]))}: {d.get('msg')}" for d in detail]
        return f"Upstream rejected the hospital ({'; '.join(parts)})"
    if isinstance(detail, str):
        return f"Upstream HTTP {response.status_code}: {detail}"
    return f"Upstream HTTP {response.status_code}"
