"""Request and response models of the bulk API."""

from uuid import UUID

from pydantic import BaseModel, Field

from app.services.csv_parser import HospitalRow, Issue, ParsedCsv
from app.services.processor import BulkJob, JobStatus, RowStatus


class ValidationReport(BaseModel):
    """Result of checking a CSV. Nothing is sent to the Hospital Directory API."""

    valid: bool = Field(description="True when the file can be processed as it is.")
    total_rows: int = Field(description="Data rows found (header and blank lines not counted).")
    hospitals: list[HospitalRow] = Field(description="Rows that passed every check.")
    errors: list[Issue] = Field(description="Every problem found; any error blocks processing.")
    warnings: list[Issue] = Field(description="Worth a look, but processing is allowed.")

    @classmethod
    def from_parsed(cls, parsed: ParsedCsv) -> "ValidationReport":
        return cls(
            valid=parsed.valid,
            total_rows=parsed.total_rows,
            hospitals=parsed.rows,
            errors=parsed.errors,
            warnings=parsed.warnings,
        )


class HospitalResult(BaseModel):
    row: int = Field(description="Data row in the CSV, counted from 1.")
    hospital_id: int | None = Field(description="ID in the Hospital Directory, once created.")
    name: str
    status: RowStatus
    error: str | None = Field(default=None, description="Why the row failed.")


class BulkResult(BaseModel):
    """Outcome of a bulk upload. Field names follow the assignment's expected response."""

    batch_id: UUID
    status: JobStatus
    total_hospitals: int
    processed_hospitals: int = Field(description="Rows that exist in the Hospital Directory.")
    failed_hospitals: int
    processing_time_seconds: float
    batch_activated: bool
    hospitals: list[HospitalResult]
    error: str | None = Field(default=None, description="Batch-level problem, e.g. activation.")
    warnings: list[str] = Field(default_factory=list)

    @classmethod
    def from_job(cls, job: BulkJob) -> "BulkResult":
        return cls(
            batch_id=job.batch_id,
            status=job.status,
            total_hospitals=job.total,
            processed_hospitals=job.processed,
            failed_hospitals=job.failed,
            processing_time_seconds=round(job.elapsed_seconds, 2),
            batch_activated=job.batch_activated,
            hospitals=[
                HospitalResult(
                    row=r.row,
                    hospital_id=r.hospital_id,
                    name=r.name,
                    status=r.status,
                    error=r.error,
                )
                for r in job.rows
            ],
            error=job.error,
            warnings=job.warnings,
        )


class BulkAccepted(BaseModel):
    """An upload accepted for processing in the background (`?mode=async`)."""

    batch_id: UUID
    status: JobStatus
    total_hospitals: int
    status_url: str = Field(description="Poll this URL (GET) for progress and the final result.")
    warnings: list[str] = Field(default_factory=list)


def csv_warnings(issues: list[Issue]) -> list[str]:
    """CSV warnings as the one-line form used in bulk responses."""
    return [f"Row {w.row}: {w.message}" for w in issues]
