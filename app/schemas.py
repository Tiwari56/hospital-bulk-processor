"""Request and response models of the bulk API."""

from pydantic import BaseModel, Field

from app.services.csv_parser import HospitalRow, Issue, ParsedCsv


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
