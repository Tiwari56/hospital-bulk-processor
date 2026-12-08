"""An in-memory stand-in for the Hospital Directory API, with switches for failure cases."""

import asyncio
from datetime import UTC, datetime
from uuid import UUID

from app.clients.directory import Hospital, UpstreamError
from app.services.csv_parser import HospitalRow


class FakeDirectory:
    def __init__(self, *, delay: float = 0.0) -> None:
        self.delay = delay
        self.hospitals: list[Hospital] = []
        self.create_calls: list[str] = []
        self.activate_calls = 0
        self.list_calls = 0
        # Switches: rows named here fail; "lost" rows are created upstream but the call errors.
        self.reject: dict[str, UpstreamError] = {}
        self.lost_response: set[str] = set()
        self.activate_error: UpstreamError | None = None
        self.activate_count_offset = 0
        self.delete_error: UpstreamError | None = None
        self.delete_calls = 0
        self.in_flight = 0
        self.peak_in_flight = 0

    async def create_hospital(self, row: HospitalRow, batch_id: UUID) -> Hospital:
        self.create_calls.append(row.name)
        self.in_flight += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delay)
            if row.name in self.reject:
                raise self.reject[row.name]
            hospital = Hospital(
                id=1000 + len(self.hospitals),
                name=row.name,
                address=row.address,
                phone=row.phone,
                creation_batch_id=batch_id,
                active=False,
                created_at=datetime.now(UTC),
            )
            self.hospitals.append(hospital)
            if row.name in self.lost_response:
                self.lost_response.discard(row.name)
                raise UpstreamError("ReadTimeout", maybe_created=True)
            return hospital
        finally:
            self.in_flight -= 1

    async def activate_batch(self, batch_id: UUID) -> int:
        self.activate_calls += 1
        if self.activate_error is not None:
            raise self.activate_error
        batch = [h for h in self.hospitals if h.creation_batch_id == batch_id]
        for h in batch:
            h.active = True
        return len(batch) + self.activate_count_offset

    async def list_batch(self, batch_id: UUID) -> list[Hospital]:
        self.list_calls += 1
        return [h for h in self.hospitals if h.creation_batch_id == batch_id]

    async def delete_batch(self, batch_id: UUID) -> int:
        self.delete_calls += 1
        if self.delete_error is not None:
            raise self.delete_error
        before = len(self.hospitals)
        self.hospitals = [h for h in self.hospitals if h.creation_batch_id != batch_id]
        return before - len(self.hospitals)


def rejected(message: str = "Upstream HTTP 422", status: int = 422) -> UpstreamError:
    return UpstreamError(message, status_code=status)


def timed_out() -> UpstreamError:
    return UpstreamError("ReadTimeout", maybe_created=True)
