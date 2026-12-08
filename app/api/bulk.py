from http import HTTPStatus

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.api.deps import CsvUpload, ProcessorDep, SettingsDep
from app.schemas import BulkResult, ValidationReport
from app.services.csv_parser import parse_hospital_csv
from app.services.processor import BulkJob

router = APIRouter(prefix="/hospitals/bulk", tags=["bulk"])

UPLOAD_ERRORS: dict[int | str, dict[str, object]] = {
    413: {"description": "File too large"},
    415: {"description": "Not a CSV file"},
}


@router.post(
    "",
    response_model=BulkResult,
    summary="Create hospitals from a CSV and activate them as one batch",
    responses={
        **UPLOAD_ERRORS,
        422: {"model": ValidationReport, "description": "CSV failed validation; nothing created"},
    },
)
async def bulk_create(
    data: CsvUpload, settings: SettingsDep, processor: ProcessorDep
) -> BulkResult | JSONResponse:
    """Validate the CSV, create every hospital under a new batch ID in parallel, and activate
    the batch once all of them exist.

    The response is `200` whenever the CSV was valid; `status` tells how processing went:
    `completed`, `partially_failed`, `failed` or `activation_failed`. Rows are never activated
    unless all of them were created, so a failed upload leaves nothing visible.
    """
    parsed = parse_hospital_csv(data, max_rows=settings.max_rows)
    if not parsed.valid:
        report = ValidationReport.from_parsed(parsed)
        return JSONResponse(report.model_dump(mode="json"), HTTPStatus.UNPROCESSABLE_ENTITY)

    job = await processor.run(BulkJob.new(parsed.rows))
    return BulkResult.from_job(job, parsed.warnings)


@router.post("/validate", summary="Check a CSV without creating anything", responses=UPLOAD_ERRORS)
async def validate_csv(data: CsvUpload, settings: SettingsDep) -> ValidationReport:
    """Run every check `POST /hospitals/bulk` runs, and report all problems at once.

    Problems with the file's content come back as `200` with `valid: false`, because the
    report is the answer. Only an unusable upload (wrong type, too large) is an HTTP error.
    """
    return ValidationReport.from_parsed(parse_hospital_csv(data, max_rows=settings.max_rows))
