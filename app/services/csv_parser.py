"""Parse and validate a hospital CSV upload.

Pure functions: bytes in, a ParsedCsv out. No HTTP and no I/O, so every rule is unit-tested
directly. Problems with the content never raise; they are collected so the caller can report
every one of them at once.

Rules
- UTF-8, with or without a byte-order mark (spreadsheet exports often add one).
- Header row optional. The first row is a header if any cell is exactly name, address or
  phone (case and spaces ignored). A header may order the columns freely; it must contain
  name and address, may contain phone, and nothing else.
- Without a header the columns are name,address,phone; phone may be blank or left out.
- Blank lines are skipped. Rows are numbered from 1, counting data rows only.
- Trailing empty cells are ignored (spreadsheets often add trailing commas).
"""

import csv
import io
from dataclasses import dataclass

KNOWN_COLUMNS = ("name", "address", "phone")
REQUIRED_COLUMNS = ("name", "address")
MAX_LENGTH = {"name": 255, "address": 255, "phone": 50}


@dataclass(frozen=True)
class HospitalRow:
    row: int
    name: str
    address: str
    phone: str | None


@dataclass(frozen=True)
class Issue:
    message: str
    row: int | None = None
    line: int | None = None
    field: str | None = None


@dataclass(frozen=True)
class ParsedCsv:
    total_rows: int
    rows: list[HospitalRow]
    errors: list[Issue]
    warnings: list[Issue]

    @property
    def valid(self) -> bool:
        return not self.errors


def parse_hospital_csv(data: bytes, *, max_rows: int) -> ParsedCsv:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _file_error("File must be UTF-8 encoded text.")

    records: list[tuple[int, list[str]]] = []
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        for raw in reader:
            cells = _trim(raw)
            if cells:
                records.append((reader.line_num, cells))
    except csv.Error as exc:
        return _file_error(f"File is not valid CSV (line {reader.line_num}): {exc}.")

    columns: tuple[str, ...] = KNOWN_COLUMNS
    if records and _looks_like_header(records[0][1]):
        line, header = records.pop(0)
        columns, header_errors = _check_header(header, line)
        if header_errors:
            return ParsedCsv(len(records), [], header_errors, [])

    if not records:
        return _file_error("File has no hospital rows.")

    errors: list[Issue] = []
    if len(records) > max_rows:
        errors.append(Issue(f"File has {len(records)} hospital rows; the limit is {max_rows}."))

    rows: list[HospitalRow] = []
    warnings: list[Issue] = []
    first_seen: dict[tuple[str, str, str], int] = {}
    for number, (line, cells) in enumerate(records, start=1):
        row, row_errors = _parse_row(number, line, cells, columns)
        errors.extend(row_errors)
        if row is None:
            continue
        rows.append(row)
        key = (row.name.casefold(), row.address.casefold(), (row.phone or "").casefold())
        if key in first_seen:
            warnings.append(
                Issue(f"Same hospital as row {first_seen[key]}.", row=number, line=line)
            )
        else:
            first_seen[key] = number

    return ParsedCsv(len(records), rows, errors, warnings)


def _file_error(message: str) -> ParsedCsv:
    return ParsedCsv(0, [], [Issue(message)], [])


def _trim(cells: list[str]) -> list[str]:
    """Strip each cell and drop empty cells at the end of the row."""
    trimmed = [cell.strip() for cell in cells]
    while trimmed and not trimmed[-1]:
        trimmed.pop()
    return trimmed


def _looks_like_header(cells: list[str]) -> bool:
    return any(cell.casefold() in KNOWN_COLUMNS for cell in cells)


def _check_header(header: list[str], line: int) -> tuple[tuple[str, ...], list[Issue]]:
    names = tuple(cell.casefold() for cell in header)
    errors: list[Issue] = []
    unknown = [name or "(blank)" for name in names if name not in KNOWN_COLUMNS]
    if unknown:
        errors.append(Issue(f"Unknown column(s): {', '.join(unknown)}.", line=line))
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        errors.append(Issue(f"Duplicate column(s): {', '.join(duplicates)}.", line=line))
    missing = [name for name in REQUIRED_COLUMNS if name not in names]
    if missing:
        errors.append(Issue(f"Missing required column(s): {', '.join(missing)}.", line=line))
    return names, errors


def _parse_row(
    number: int, line: int, cells: list[str], columns: tuple[str, ...]
) -> tuple[HospitalRow | None, list[Issue]]:
    if len(cells) > len(columns):
        expected = ",".join(columns)
        return None, [Issue(f"Too many columns; expected {expected}.", row=number, line=line)]

    values = dict(zip(columns, cells + [""] * (len(columns) - len(cells)), strict=True))
    errors = [
        Issue(f"{column} is required.", row=number, line=line, field=column)
        for column in REQUIRED_COLUMNS
        if not values[column]
    ]
    errors += [
        Issue(f"{column} is longer than {limit} characters.", row=number, line=line, field=column)
        for column, limit in MAX_LENGTH.items()
        if len(values.get(column, "")) > limit
    ]
    if errors:
        return None, errors
    return HospitalRow(number, values["name"], values["address"], values.get("phone") or None), []
