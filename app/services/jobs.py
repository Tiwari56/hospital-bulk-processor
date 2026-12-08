"""Where bulk jobs live between requests, and the background tasks that run them.

The store sits behind a small interface so a shared one (Redis, a database table) can replace it
when the service runs more than one worker. Today it runs one, so memory is enough.
"""

import asyncio
import logging
from collections import OrderedDict
from typing import Protocol
from uuid import UUID

from app.services.processor import BulkJob, BulkProcessor

logger = logging.getLogger(__name__)


class JobStore(Protocol):
    def add(self, job: BulkJob) -> None: ...
    def get(self, batch_id: UUID) -> BulkJob | None: ...


class InMemoryJobStore:
    """Jobs kept in this process's memory: lost on restart and not shared between workers.

    Holds at most `max_jobs`. When full, the oldest finished job is dropped; a running job is
    never dropped.
    """

    def __init__(self, max_jobs: int = 1000) -> None:
        self._jobs: OrderedDict[UUID, BulkJob] = OrderedDict()
        self._max_jobs = max_jobs

    def add(self, job: BulkJob) -> None:
        self._jobs[job.batch_id] = job
        while len(self._jobs) > self._max_jobs:
            oldest = next((k for k, j in self._jobs.items() if not j.is_running), None)
            if oldest is None:
                break
            del self._jobs[oldest]

    def get(self, batch_id: UUID) -> BulkJob | None:
        return self._jobs.get(batch_id)

    def __len__(self) -> int:
        return len(self._jobs)


class JobRunner:
    """Runs jobs as asyncio tasks after the response has been sent.

    It keeps a reference to every task (asyncio holds only weak ones), and on shutdown gives
    running jobs a grace period to finish before cancelling them.
    """

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[BulkJob]] = set()

    def start(self, processor: BulkProcessor, job: BulkJob) -> None:
        task = asyncio.create_task(processor.run(job), name=f"bulk-{job.batch_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @property
    def running(self) -> int:
        return len(self._tasks)

    async def aclose(self, grace_seconds: float = 0.0) -> None:
        if not self._tasks:
            return
        _, pending = await asyncio.wait(set(self._tasks), timeout=grace_seconds)
        if pending:
            logger.warning("cancelling unfinished bulk jobs", extra={"count": len(pending)})
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
