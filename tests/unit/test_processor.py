import asyncio
import time
from uuid import UUID

from app.clients.directory import Hospital, UpstreamError
from app.services.csv_parser import HospitalRow
from app.services.processor import BulkJob, BulkProcessor, JobStatus, RowStatus
from tests.fakes import FakeDirectory, rejected, timed_out


def rows(*names: str) -> list[HospitalRow]:
    return [HospitalRow(i, name, f"{i} Main St", None) for i, name in enumerate(names, start=1)]


async def run(directory: FakeDirectory, job: BulkJob, concurrency: int = 20) -> BulkJob:
    return await BulkProcessor(directory, job_concurrency=concurrency).run(job)


# --- All rows succeed -----------------------------------------------------------------------


async def test_all_rows_created_then_batch_activated() -> None:
    directory = FakeDirectory()

    job = await run(directory, BulkJob.new(rows("A", "B", "C")))

    assert job.status is JobStatus.COMPLETED
    assert job.batch_activated is True
    assert (job.total, job.processed, job.failed) == (3, 3, 0)
    assert [(r.row, r.status) for r in job.rows] == [
        (1, RowStatus.CREATED_AND_ACTIVATED),
        (2, RowStatus.CREATED_AND_ACTIVATED),
        (3, RowStatus.CREATED_AND_ACTIVATED),
    ]
    assert all(r.hospital_id is not None for r in job.rows)
    assert all(h.active and h.creation_batch_id == job.batch_id for h in directory.hospitals)
    assert directory.activate_calls == 1


async def test_rows_are_created_in_parallel() -> None:
    directory = FakeDirectory(delay=0.2)
    started = time.perf_counter()

    job = await run(directory, BulkJob.new(rows(*[f"H{i}" for i in range(20)])))

    elapsed = time.perf_counter() - started
    assert job.status is JobStatus.COMPLETED
    assert directory.peak_in_flight == 20
    assert elapsed < 1.0  # one at a time would take 4 s
    assert 0.2 <= job.processing_seconds < 1.0


async def test_job_concurrency_limit_is_respected() -> None:
    directory = FakeDirectory(delay=0.01)

    await run(directory, BulkJob.new(rows(*[f"H{i}" for i in range(20)])), concurrency=5)

    assert directory.peak_in_flight == 5


# --- Some rows fail -------------------------------------------------------------------------


async def test_failed_row_blocks_activation() -> None:
    directory = FakeDirectory()
    directory.reject["B"] = rejected("Upstream rejected the hospital (name: too short)")

    job = await run(directory, BulkJob.new(rows("A", "B", "C")))

    assert job.status is JobStatus.PARTIALLY_FAILED
    assert job.batch_activated is False
    assert directory.activate_calls == 0
    assert [r.status for r in job.rows] == [RowStatus.CREATED, RowStatus.FAILED, RowStatus.CREATED]
    assert job.rows[1].error == "Upstream rejected the hospital (name: too short)"
    assert (job.processed, job.failed) == (2, 1)
    assert not any(h.active for h in directory.hospitals)


async def test_every_row_failing_is_status_failed() -> None:
    directory = FakeDirectory()
    directory.reject = {"A": rejected(), "B": rejected()}

    job = await run(directory, BulkJob.new(rows("A", "B")))

    assert job.status is JobStatus.FAILED
    assert job.processed == 0


async def test_unexpected_exception_fails_only_that_row() -> None:
    class Broken(FakeDirectory):
        async def create_hospital(self, row: HospitalRow, batch_id: UUID) -> Hospital:
            if row.name == "B":
                raise RuntimeError("bug")
            return await super().create_hospital(row, batch_id)

    job = await run(Broken(), BulkJob.new(rows("A", "B")))

    assert [r.status for r in job.rows] == [RowStatus.CREATED, RowStatus.FAILED]
    assert job.rows[1].error == "Internal error"


# --- Timeouts: the create may have worked ---------------------------------------------------


async def test_timed_out_create_found_in_batch_counts_as_created() -> None:
    directory = FakeDirectory()
    directory.lost_response.add("B")  # created upstream, but our call timed out

    job = await run(directory, BulkJob.new(rows("A", "B", "C")))

    assert job.status is JobStatus.COMPLETED
    assert len(directory.hospitals) == 3  # no duplicate
    assert directory.create_calls.count("B") == 1
    assert job.rows[1].hospital_id == next(h.id for h in directory.hospitals if h.name == "B")


async def test_timed_out_create_not_in_batch_is_failed() -> None:
    directory = FakeDirectory()
    directory.reject["B"] = timed_out()

    job = await run(directory, BulkJob.new(rows("A", "B")))

    assert job.status is JobStatus.PARTIALLY_FAILED
    assert job.rows[1].status is RowStatus.FAILED
    assert job.rows[1].maybe_created is True  # a resume checks the batch again first
    assert job.rows[1].error == (
        "ReadTimeout. The hospital may have been created anyway; "
        "a resume checks the batch before retrying it."
    )


async def test_identical_rows_each_need_their_own_hospital() -> None:
    directory = FakeDirectory()
    job = BulkJob.new([HospitalRow(1, "Twin", "1 St", None), HospitalRow(2, "Twin", "1 St", None)])
    directory.lost_response.add("Twin")  # only the first call's response is lost

    job = await run(directory, job)

    ids = [r.hospital_id for r in job.rows]
    assert job.status is JobStatus.COMPLETED
    assert len(set(ids)) == 2
    assert len(directory.hospitals) == 2


# --- Activation -----------------------------------------------------------------------------


async def test_activation_failure_keeps_rows_created() -> None:
    directory = FakeDirectory()
    directory.activate_error = rejected("Upstream HTTP 503", status=503)

    job = await run(directory, BulkJob.new(rows("A", "B")))

    assert job.status is JobStatus.ACTIVATION_FAILED
    assert job.batch_activated is False
    assert job.error == "Upstream HTTP 503"
    assert all(r.status is RowStatus.CREATED for r in job.rows)


async def test_activation_count_mismatch_is_a_warning() -> None:
    directory = FakeDirectory()
    directory.activate_count_offset = 1

    job = await run(directory, BulkJob.new(rows("A", "B")))

    assert job.status is JobStatus.COMPLETED
    assert job.warnings == ["Activation reported 3 hospitals; this upload created 2."]


# --- Running again resumes ------------------------------------------------------------------


async def test_second_run_retries_only_failed_rows_then_activates() -> None:
    directory = FakeDirectory()
    directory.reject["B"] = rejected("Upstream HTTP 503", status=503)
    job = await run(directory, BulkJob.new(rows("A", "B", "C")))
    assert job.status is JobStatus.PARTIALLY_FAILED

    directory.reject.clear()
    job = await run(directory, job)

    assert job.status is JobStatus.COMPLETED
    assert directory.create_calls == ["A", "B", "C", "B"]
    assert len(directory.hospitals) == 3


async def test_resume_checks_batch_before_reposting_an_unsure_row() -> None:
    directory = FakeDirectory()
    directory.reject["B"] = timed_out()
    job = await run(directory, BulkJob.new(rows("A", "B")))
    # The upstream finished B after we gave up on it.
    directory.reject.clear()
    await directory.create_hospital(HospitalRow(2, "B", "2 Main St", None), job.batch_id)
    calls_before = len(directory.create_calls)

    job = await run(directory, job)

    assert job.status is JobStatus.COMPLETED
    assert len(directory.create_calls) == calls_before  # found it, did not post again
    assert len(directory.hospitals) == 2


async def test_resume_after_activation_failure_only_activates() -> None:
    directory = FakeDirectory()
    directory.activate_error = rejected("Upstream HTTP 503", status=503)
    job = await run(directory, BulkJob.new(rows("A", "B")))

    directory.activate_error = None
    job = await run(directory, job)

    assert job.status is JobStatus.COMPLETED
    assert directory.create_calls == ["A", "B"]
    assert directory.activate_calls == 2


async def test_unsure_rows_stay_failed_when_batch_cannot_be_read() -> None:
    class NoList(FakeDirectory):
        async def list_batch(self, batch_id: UUID) -> list[Hospital]:
            raise rejected("Upstream HTTP 503", status=503)

    directory = NoList()
    directory.lost_response.add("B")

    job = await run(directory, BulkJob.new(rows("A", "B")))

    assert job.status is JobStatus.PARTIALLY_FAILED
    assert job.rows[1].maybe_created is True


# --- Internal errors and live progress ------------------------------------------------------


async def test_internal_error_ends_job_as_failed_not_processing() -> None:
    class Broken(FakeDirectory):
        async def activate_batch(self, batch_id: UUID) -> int:
            raise RuntimeError("bug")

    job = await run(Broken(), BulkJob.new(rows("A")))

    assert job.status is JobStatus.FAILED
    assert job.error == "Internal error: processing stopped."
    assert job.run_started is None


async def test_elapsed_time_grows_while_running() -> None:
    job = BulkJob.new(rows("A"))
    task = asyncio.create_task(run(FakeDirectory(delay=0.2), job))
    await asyncio.sleep(0.1)

    assert job.is_running
    assert job.processing_seconds == 0.0
    assert 0.05 < job.elapsed_seconds < 0.2
    await task
    assert not job.is_running
    assert job.elapsed_seconds == job.processing_seconds >= 0.2


def test_new_job_keeps_csv_warnings() -> None:
    job = BulkJob.new(rows("A"), warnings=["Row 2: Same hospital as row 1."])

    assert job.warnings == ["Row 2: Same hospital as row 1."]


# --- Rollback -------------------------------------------------------------------------------


async def rollback(directory: FakeDirectory, job: BulkJob) -> BulkJob:
    await BulkProcessor(directory).rollback(job)
    return job


async def test_rollback_deletes_batch_and_marks_rows() -> None:
    directory = FakeDirectory()
    job = await run(directory, BulkJob.new(rows("A", "B")))

    job = await rollback(directory, job)

    assert job.status is JobStatus.ROLLED_BACK
    assert job.batch_activated is False
    assert directory.hospitals == []
    assert all(r.status is RowStatus.ROLLED_BACK for r in job.rows)
    assert job.processed == 0
    assert job.warnings == []


async def test_rollback_also_removes_hospitals_an_unsure_create_left() -> None:
    class NoList(FakeDirectory):
        async def list_batch(self, batch_id: UUID) -> list[Hospital]:
            raise rejected("Upstream HTTP 503", status=503)

    directory = NoList()
    directory.lost_response.add("B")  # created upstream, but we could not confirm it
    job = await run(directory, BulkJob.new(rows("A", "B")))

    job = await rollback(directory, job)

    assert directory.hospitals == []
    assert job.warnings == ["Rollback deleted 2 hospitals; this upload had created 1."]


async def test_failed_rollback_keeps_previous_status() -> None:
    directory = FakeDirectory()
    job = await run(directory, BulkJob.new(rows("A")))
    directory.delete_error = rejected("Upstream HTTP 503", status=503)

    try:
        await rollback(directory, job)
    except UpstreamError as exc:
        assert exc.message == "Upstream HTTP 503"
    else:
        raise AssertionError("expected UpstreamError")

    assert job.status is JobStatus.COMPLETED
    assert len(directory.hospitals) == 1


async def test_job_counts_as_running_while_rolling_back() -> None:
    class SlowDelete(FakeDirectory):
        async def delete_batch(self, batch_id: UUID) -> int:
            await asyncio.sleep(0.05)
            return await super().delete_batch(batch_id)

    directory = SlowDelete()
    job = await run(directory, BulkJob.new(rows("A")))

    task = asyncio.create_task(rollback(directory, job))
    await asyncio.sleep(0.01)

    assert job.status is JobStatus.ROLLING_BACK
    assert job.is_running
    await task
