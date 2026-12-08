import asyncio
from uuid import uuid4

from app.services.csv_parser import HospitalRow
from app.services.jobs import InMemoryJobStore, JobRunner
from app.services.processor import BulkJob, BulkProcessor, JobStatus
from tests.fakes import FakeDirectory


def job(status: JobStatus = JobStatus.COMPLETED) -> BulkJob:
    j = BulkJob.new([HospitalRow(1, "A", "1 St", None)])
    j.status = status
    return j


# --- Store ----------------------------------------------------------------------------------


def test_store_returns_added_job_and_none_for_unknown() -> None:
    store = InMemoryJobStore()
    j = job()

    store.add(j)

    assert store.get(j.batch_id) is j
    assert store.get(uuid4()) is None


def test_full_store_drops_oldest_finished_job_never_a_running_one() -> None:
    store = InMemoryJobStore(max_jobs=2)
    running, finished, newest = job(JobStatus.PROCESSING), job(), job()

    for j in (running, finished, newest):
        store.add(j)

    assert len(store) == 2
    assert store.get(running.batch_id) is running
    assert store.get(finished.batch_id) is None
    assert store.get(newest.batch_id) is newest


def test_store_may_exceed_limit_rather_than_drop_running_jobs() -> None:
    store = InMemoryJobStore(max_jobs=1)

    store.add(job(JobStatus.PROCESSING))
    store.add(job(JobStatus.PROCESSING))

    assert len(store) == 2


# --- Runner ---------------------------------------------------------------------------------


async def test_runner_processes_job_in_background() -> None:
    runner = JobRunner()
    j = BulkJob.new([HospitalRow(1, "A", "1 St", None)])

    runner.start(BulkProcessor(FakeDirectory(delay=0.05)), j)

    assert runner.running == 1
    assert j.is_running
    await runner.aclose(grace_seconds=1)
    assert j.status is JobStatus.COMPLETED
    assert runner.running == 0


async def test_shutdown_cancels_jobs_still_running_after_grace() -> None:
    runner = JobRunner()
    j = BulkJob.new([HospitalRow(1, "A", "1 St", None)])
    runner.start(BulkProcessor(FakeDirectory(delay=10)), j)
    await asyncio.sleep(0)  # let it start

    await runner.aclose(grace_seconds=0.01)

    assert runner.running == 0
    assert j.run_started is None  # the run's bookkeeping still happened


async def test_shutdown_with_nothing_running_returns_at_once() -> None:
    await JobRunner().aclose(grace_seconds=100)
