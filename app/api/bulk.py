from enum import StrEnum
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.api.deps import CsvUpload, JobStoreDep, ProcessorDep, RunnerDep, SettingsDep
from app.clients.directory import UpstreamError
from app.schemas import BulkAccepted, BulkResult, ValidationReport, csv_warnings
from app.services.csv_parser import parse_hospital_csv
from app.services.jobs import JobRunner, JobStore
from app.services.processor import RESUMABLE, BulkJob, BulkProcessor, JobStatus

router = APIRouter(prefix="/hospitals/bulk", tags=["bulk"])

Responses = dict[int | str, dict[str, object]]

UPLOAD_ERRORS: Responses = {
    413: {"description": "File too large"},
    415: {"description": "Not a CSV file"},
}
UNKNOWN_BATCH = (
    "No upload with this batch ID. Uploads are kept in memory, so they are lost when the "
    "service restarts."
)
BUSY = "This upload is being processed or rolled back; wait until it finishes."
NOT_RESUMABLE = {
    JobStatus.PROCESSING: BUSY,
    JobStatus.ROLLING_BACK: BUSY,
    JobStatus.COMPLETED: "This upload is already completed; there is nothing to resume.",
    JobStatus.ROLLED_BACK: "This upload was rolled back; upload the CSV again instead.",
}
NOT_FOUND: Responses = {404: {"description": "Unknown batch ID"}}


class Mode(StrEnum):
    SYNC = "sync"
    ASYNC = "async"


ModeQuery = Annotated[
    Mode,
    Query(description="`sync`: wait for the result. `async`: return 202 at once and poll."),
]
ACCEPTED: Responses = {
    202: {"model": BulkAccepted, "description": "Accepted (`mode=async`); poll status_url"}
}


def find_job(store: JobStore, batch_id: UUID) -> BulkJob:
    job = store.get(batch_id)
    if job is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, UNKNOWN_BATCH)
    return job


async def process(
    request: Request, job: BulkJob, processor: BulkProcessor, runner: JobRunner, mode: Mode
) -> BulkResult | JSONResponse:
    """Run the job now and return its result, or start it in the background and return 202."""
    if mode is Mode.SYNC:
        await processor.run(job)
        return BulkResult.from_job(job)
    runner.start(processor, job)
    status_url = str(request.url_for("get_bulk_job", batch_id=job.batch_id))
    accepted = BulkAccepted(
        batch_id=job.batch_id,
        status=job.status,
        total_hospitals=job.total,
        status_url=status_url,
        warnings=job.warnings,
    )
    return JSONResponse(
        accepted.model_dump(mode="json"), HTTPStatus.ACCEPTED, headers={"Location": status_url}
    )


@router.post(
    "",
    response_model=BulkResult,
    summary="Create hospitals from a CSV and activate them as one batch",
    responses={
        **UPLOAD_ERRORS,
        **ACCEPTED,
        422: {"model": ValidationReport, "description": "CSV failed validation; nothing created"},
    },
)
async def bulk_create(
    request: Request,
    data: CsvUpload,
    settings: SettingsDep,
    processor: ProcessorDep,
    store: JobStoreDep,
    runner: RunnerDep,
    mode: ModeQuery = Mode.SYNC,
) -> BulkResult | JSONResponse:
    """Validate the CSV, create every hospital under a new batch ID in parallel, and activate
    the batch once all of them exist.

    The response is `200` whenever the CSV was valid; `status` tells how processing went:
    `completed`, `partially_failed`, `failed` or `activation_failed`. Rows are never activated
    unless all of them were created, so a failed upload leaves nothing visible.

    With `mode=async` the CSV is still validated first (`422` if invalid), then the upload is
    processed in the background: the `202` response gives `status_url` (also in `Location`),
    which shows live progress and finally the same result the sync mode returns.
    """
    parsed = parse_hospital_csv(data, max_rows=settings.max_rows)
    if not parsed.valid:
        report = ValidationReport.from_parsed(parsed)
        return JSONResponse(report.model_dump(mode="json"), HTTPStatus.UNPROCESSABLE_ENTITY)

    job = BulkJob.new(parsed.rows, warnings=csv_warnings(parsed.warnings))
    store.add(job)
    return await process(request, job, processor, runner, mode)


@router.post("/validate", summary="Check a CSV without creating anything", responses=UPLOAD_ERRORS)
async def validate_csv(data: CsvUpload, settings: SettingsDep) -> ValidationReport:
    """Run every check `POST /hospitals/bulk` runs, and report all problems at once.

    Problems with the file's content come back as `200` with `valid: false`, because the
    report is the answer. Only an unusable upload (wrong type, too large) is an HTTP error.
    """
    return ValidationReport.from_parsed(parse_hospital_csv(data, max_rows=settings.max_rows))


@router.get(
    "/{batch_id}",
    name="get_bulk_job",
    summary="Progress and result of an upload",
    responses=NOT_FOUND,
)
async def get_bulk_job(batch_id: UUID, store: JobStoreDep) -> BulkResult:
    """The upload's current state, in the same shape `POST /hospitals/bulk` returns.

    While `status` is `processing`, the counts and each row's `status` change as rows are
    created; poll until it is anything else.
    """
    return BulkResult.from_job(find_job(store, batch_id))


@router.post(
    "/{batch_id}/resume",
    response_model=BulkResult,
    summary="Retry the failed rows of an upload, then activate it",
    responses={**ACCEPTED, **NOT_FOUND, 409: {"description": "Nothing to resume right now"}},
)
async def resume_bulk_job(
    request: Request,
    batch_id: UUID,
    store: JobStoreDep,
    processor: ProcessorDep,
    runner: RunnerDep,
    mode: ModeQuery = Mode.SYNC,
) -> BulkResult | JSONResponse:
    """Continue an upload that ended `partially_failed`, `failed` or `activation_failed`.

    Created rows are kept. Rows whose create may have worked (it timed out) are first looked up
    in the batch, so nothing is created twice. The rest are retried, and the batch is activated
    once every row exists. Returns `409` if the upload is completed, rolled back, or busy.
    """
    job = find_job(store, batch_id)
    if job.status not in RESUMABLE:
        raise HTTPException(HTTPStatus.CONFLICT, NOT_RESUMABLE[job.status])
    job.status = JobStatus.PROCESSING  # claimed before any await: a second resume gets 409
    return await process(request, job, processor, runner, mode)


@router.delete(
    "/{batch_id}",
    summary="Roll back an upload: delete its hospitals",
    responses={
        **NOT_FOUND,
        409: {"description": "The upload is being processed"},
        502: {"description": "The Hospital Directory API could not delete the batch"},
    },
)
async def rollback_bulk_job(
    batch_id: UUID, store: JobStoreDep, processor: ProcessorDep
) -> BulkResult:
    """Delete every hospital created under the upload's batch ID, activated or not, and mark
    the upload `rolled_back`. Safe to repeat.
    """
    job = find_job(store, batch_id)
    if job.is_running:
        raise HTTPException(HTTPStatus.CONFLICT, BUSY)
    try:
        await processor.rollback(job)
    except UpstreamError as exc:
        raise HTTPException(
            HTTPStatus.BAD_GATEWAY, f"Could not delete the batch: {exc.message}"
        ) from exc
    return BulkResult.from_job(job)
