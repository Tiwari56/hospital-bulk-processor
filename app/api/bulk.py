from fastapi import APIRouter

from app.api.deps import CsvUpload, SettingsDep
from app.schemas import ValidationReport
from app.services.csv_parser import parse_hospital_csv

router = APIRouter(prefix="/hospitals/bulk", tags=["bulk"])


@router.post(
    "/validate",
    summary="Check a CSV without creating anything",
    responses={413: {"description": "File too large"}, 415: {"description": "Not a CSV file"}},
)
async def validate_csv(data: CsvUpload, settings: SettingsDep) -> ValidationReport:
    """Run every check `POST /hospitals/bulk` runs, and report all problems at once.

    Problems with the file's content come back as `200` with `valid: false`, because the
    report is the answer. Only an unusable upload (wrong type, too large) is an HTTP error.
    """
    return ValidationReport.from_parsed(parse_hospital_csv(data, max_rows=settings.max_rows))
