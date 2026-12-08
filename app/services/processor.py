"""The bulk workflow: create every row in parallel, then activate the batch only if all exist.

A BulkJob holds the state of one upload. `BulkProcessor.run` only touches rows that are still
pending or failed, so running it again on the same job resumes it: created rows are kept, failed
ones are retried, and activation happens once nothing is missing. `BulkProcessor.rollback`
deletes the whole batch upstream.
"""

import asyncio
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from app.clients.directory import Hospital, UpstreamError
from app.services.csv_parser import HospitalRow

logger = logging.getLogger(__name__)


class HospitalDirectory(Protocol):
    """What the processor needs from the upstream API (DirectoryClient, or a fake in tests)."""

    async def create_hospital(self, row: HospitalRow, batch_id: UUID) -> Hospital: ...
    async def activate_batch(self, batch_id: UUID) -> int: ...
    async def list_batch(self, batch_id: UUID) -> list[Hospital]: ...
    async def delete_batch(self, batch_id: UUID) -> int: ...


class RowStatus(StrEnum):
    PENDING = "pending"
    CREATED = "created"  # exists upstream, still inactive
    CREATED_AND_ACTIVATED = "created_and_activated"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"  # deleted from the Hospital Directory


class JobStatus(StrEnum):
    PROCESSING = "processing"
    COMPLETED = "completed"
    PARTIALLY_FAILED = "partially_failed"  # some rows created, some failed; not activated
    FAILED = "failed"  # no row could be created, or processing stopped on an internal error
    ACTIVATION_FAILED = "activation_failed"  # every row created, activation call failed
    ROLLING_BACK = "rolling_back"
    ROLLED_BACK = "rolled_back"  # the batch was deleted from the Hospital Directory


MAYBE_CREATED_NOTE = (
    "The hospital may have been created anyway; a resume checks the batch before retrying it."
)
RESUMABLE = {JobStatus.PARTIALLY_FAILED, JobStatus.FAILED, JobStatus.ACTIVATION_FAILED}


@dataclass
class RowResult:
    row: int
    name: str
    address: str
    phone: str | None
    status: RowStatus = RowStatus.PENDING
    hospital_id: int | None = None
    error: str | None = None
    maybe_created: bool = False  # the create call may have succeeded despite the error

    @property
    def is_created(self) -> bool:
        return self.status in (RowStatus.CREATED, RowStatus.CREATED_AND_ACTIVATED)

    @property
    def key(self) -> tuple[str, str, str | None]:
        return (self.name, self.address, self.phone)


@dataclass
class BulkJob:
    batch_id: UUID
    rows: list[RowResult]
    status: JobStatus = JobStatus.PROCESSING
    batch_activated: bool = False
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    processing_seconds: float = 0.0  # summed over every finished run (first run plus resumes)
    run_started: float | None = field(default=None, repr=False)  # perf_counter while running

    @classmethod
    def new(cls, rows: Iterable[HospitalRow], warnings: Iterable[str] = ()) -> "BulkJob":
        return cls(
            batch_id=uuid4(),
            rows=[RowResult(r.row, r.name, r.address, r.phone) for r in rows],
            warnings=list(warnings),
        )

    @property
    def is_running(self) -> bool:
        """Processing or rolling back now, or accepted and about to start."""
        return self.status in (JobStatus.PROCESSING, JobStatus.ROLLING_BACK)

    @property
    def elapsed_seconds(self) -> float:
        """Processing time so far, including the run in progress."""
        current = time.perf_counter() - self.run_started if self.run_started is not None else 0.0
        return self.processing_seconds + current

    @property
    def total(self) -> int:
        return len(self.rows)

    @property
    def processed(self) -> int:
        return sum(r.is_created for r in self.rows)

    @property
    def failed(self) -> int:
        return sum(r.status is RowStatus.FAILED for r in self.rows)


class BulkProcessor:
    def __init__(self, directory: HospitalDirectory, *, job_concurrency: int = 20) -> None:
        self._directory = directory
        self._job_concurrency = job_concurrency

    async def run(self, job: BulkJob) -> BulkJob:
        job.run_started = started = time.perf_counter()
        job.status, job.error = JobStatus.PROCESSING, None
        try:
            await self._recover_maybe_created(job)  # on resume: rows an earlier run left unsure
            await self._create_missing_rows(job)
            await self._recover_maybe_created(job)
            if job.failed:
                job.status = JobStatus.PARTIALLY_FAILED if job.processed else JobStatus.FAILED
            else:
                await self._activate(job)
        except Exception:  # a bug must not leave the job "processing" forever
            logger.exception("bulk run stopped", extra={"batch_id": str(job.batch_id)})
            job.status, job.error = JobStatus.FAILED, "Internal error: processing stopped."
        finally:
            job.processing_seconds += time.perf_counter() - started
            job.run_started = None
        logger.info(
            "bulk run finished",
            extra={
                "batch_id": str(job.batch_id),
                "status": job.status,
                "processed": job.processed,
                "failed": job.failed,
            },
        )
        return job

    async def rollback(self, job: BulkJob) -> None:
        """Delete every hospital of the batch, including any an unsure create left behind.

        If the delete call fails, the job keeps its previous status and the UpstreamError is
        raised; deleting is idempotent, so the caller can simply try again.
        """
        previous, created = job.status, job.processed
        job.status = JobStatus.ROLLING_BACK
        try:
            deleted = await self._directory.delete_batch(job.batch_id)
        except BaseException:
            job.status = previous
            raise
        if deleted != created:
            job.warnings.append(
                f"Rollback deleted {deleted} hospitals; this upload had created {created}."
            )
        for row in job.rows:
            row.status, row.maybe_created = RowStatus.ROLLED_BACK, False
        job.status, job.batch_activated, job.error = JobStatus.ROLLED_BACK, False, None
        logger.info("bulk rollback", extra={"batch_id": str(job.batch_id), "deleted": deleted})

    async def _create_missing_rows(self, job: BulkJob) -> None:
        limit = asyncio.Semaphore(self._job_concurrency)

        async def create(row: RowResult) -> None:
            async with limit:
                await self._create_row(job.batch_id, row)

        todo = [r for r in job.rows if r.status in (RowStatus.PENDING, RowStatus.FAILED)]
        await asyncio.gather(*(create(r) for r in todo))

    async def _create_row(self, batch_id: UUID, row: RowResult) -> None:
        source = HospitalRow(row.row, row.name, row.address, row.phone)
        try:
            hospital = await self._directory.create_hospital(source, batch_id)
        except UpstreamError as exc:
            row.status, row.error, row.maybe_created = (
                RowStatus.FAILED,
                f"{exc.message}. {MAYBE_CREATED_NOTE}" if exc.maybe_created else exc.message,
                exc.maybe_created,
            )
        except Exception:  # one bad row must not sink the others
            logger.exception("unexpected error creating row", extra={"row": row.row})
            row.status, row.error, row.maybe_created = RowStatus.FAILED, "Internal error", True
        else:
            row.status, row.hospital_id, row.error, row.maybe_created = (
                RowStatus.CREATED,
                hospital.id,
                None,
                False,
            )

    async def _recover_maybe_created(self, job: BulkJob) -> None:
        """A timed-out create may still have worked: look in the batch before calling it failed.

        Each hospital found is matched to at most one row (by name, address and phone), so two
        identical rows need two hospitals. Rows not found keep maybe_created, so a resume checks
        again before posting: the upstream may still have been finishing the request.
        """
        unsure = [r for r in job.rows if r.status is RowStatus.FAILED and r.maybe_created]
        if not unsure:
            return
        try:
            in_batch = await self._directory.list_batch(job.batch_id)
        except UpstreamError as exc:
            logger.warning("could not check batch", extra={"error": exc.message})
            return
        claimed = {r.hospital_id for r in job.rows if r.is_created}
        unclaimed = [h for h in in_batch if h.id not in claimed]
        for row in unsure:
            match = next((h for h in unclaimed if (h.name, h.address, h.phone) == row.key), None)
            if match is not None:
                unclaimed.remove(match)
                row.status, row.hospital_id, row.error, row.maybe_created = (
                    RowStatus.CREATED,
                    match.id,
                    None,
                    False,
                )

    async def _activate(self, job: BulkJob) -> None:
        try:
            activated = await self._directory.activate_batch(job.batch_id)
        except UpstreamError as exc:
            job.status, job.error = JobStatus.ACTIVATION_FAILED, exc.message
            return
        if activated != job.processed:
            job.warnings.append(
                f"Activation reported {activated} hospitals; this upload created {job.processed}."
            )
        for row in job.rows:
            row.status = RowStatus.CREATED_AND_ACTIVATED
        job.status, job.batch_activated = JobStatus.COMPLETED, True
