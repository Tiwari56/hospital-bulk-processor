from enum import StrEnum
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.api.deps import CsvUpload, JobStoreDep, ProcessorDep, RunnerDep, SettingsDep
from app.schemas import BulkAccepted, BulkResult, ValidationReport, csv_warnings
from app.services.csv_parser import parse_hospital_csv
from app.services.processor import BulkJob

router = APIRouter(prefix="/hospitals/bulk", tags=["bulk"])

UPLOAD_ERRORS: dict[int | str, dict[str, object]] = {
    413: {"description": "File too large"},
    415: {"description": "Not a CSV file"},
}
UNKNOWN_BATCH = (
    "No upload with this batch ID. Uploads are kept in memory, so they are lost when the "
    "service restarts."
)


class Mode(StrEnum):
    SYNC = "sync"
    ASYNC = "async"


@router.post(
    "",
    response_model=BulkResult,
    summary="Create hospitals from a CSV and activate them as one batch",
    responses={
        **UPLOAD_ERRORS,
        202: {"model": BulkAccepted, "description": "Accepted (`mode=async`); poll status_url"},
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
    mode: Annotated[
        Mode,
        Query(description="`sync`: wait for the result. `async`: return 202 at once and poll."),
    ] = Mode.SYNC,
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
    if mode is Mode.ASYNC:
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

    await processor.run(job)
    return BulkResult.from_job(job)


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
    responses={404: {"description": "Unknown batch ID"}},
)
async def get_bulk_job(batch_id: UUID, store: JobStoreDep) -> BulkResult:
    """The upload's current state, in the same shape `POST /hospitals/bulk` returns.

    While `status` is `processing`, the counts and each row's `status` change as rows are
    created; poll until it is anything else.
    """
    job = store.get(batch_id)
    if job is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, UNKNOWN_BATCH)
    return BulkResult.from_job(job)
