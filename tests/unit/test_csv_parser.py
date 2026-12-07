import pytest

from app.services.csv_parser import HospitalRow, Issue, ParsedCsv, parse_hospital_csv
from tests.conftest import make_csv


def parse(text: str | bytes, max_rows: int = 20) -> ParsedCsv:
    data = text.encode() if isinstance(text, str) else text
    return parse_hospital_csv(data, max_rows=max_rows)


# --- Accepted files -------------------------------------------------------------------------


def test_header_with_all_columns() -> None:
    parsed = parse("name,address,phone\nCity Hospital,1 Main St,555-0101\n")

    assert parsed.valid
    assert parsed.total_rows == 1
    assert parsed.rows == [HospitalRow(1, "City Hospital", "1 Main St", "555-0101")]


def test_no_header_uses_name_address_phone_order() -> None:
    parsed = parse("City Hospital,1 Main St,555-0101\nRiver Clinic,2 Elm St\n")

    assert parsed.valid
    assert parsed.rows == [
        HospitalRow(1, "City Hospital", "1 Main St", "555-0101"),
        HospitalRow(2, "River Clinic", "2 Elm St", None),
    ]


def test_header_without_phone_column() -> None:
    parsed = parse("name,address\nCity Hospital,1 Main St\n")

    assert parsed.rows == [HospitalRow(1, "City Hospital", "1 Main St", None)]


def test_header_columns_in_any_order_case_and_spaces_ignored() -> None:
    parsed = parse(" Phone , ADDRESS,Name\n555-0101,1 Main St,City Hospital\n")

    assert parsed.rows == [HospitalRow(1, "City Hospital", "1 Main St", "555-0101")]


@pytest.mark.parametrize("phone_cell", [",", ",  "])
def test_blank_phone_becomes_none(phone_cell: str) -> None:
    parsed = parse(f"name,address,phone\nCity Hospital,1 Main St{phone_cell}\n")

    assert parsed.rows[0].phone is None


def test_utf8_bom_and_crlf_line_endings() -> None:
    parsed = parse("﻿name,address\r\nSão Paulo Clinic,1 Rua A\r\n".encode())

    assert parsed.valid
    assert parsed.rows[0].name == "São Paulo Clinic"


def test_quoted_field_with_comma_and_cells_trimmed() -> None:
    parsed = parse('name,address\n  City Hospital ,"1 Main St, Suite 2"\n')

    assert parsed.rows[0] == HospitalRow(1, "City Hospital", "1 Main St, Suite 2", None)


def test_blank_lines_skipped_rows_numbered_by_data_row() -> None:
    parsed = parse("name,address\n\nA,1 St\n , \nB,2 St\n")

    assert [(r.row, r.name) for r in parsed.rows] == [(1, "A"), (2, "B")]
    assert parsed.total_rows == 2


def test_trailing_empty_cells_ignored() -> None:
    parsed = parse("name,address,phone,,\nCity Hospital,1 Main St,,,\n")

    assert parsed.valid


def test_exactly_max_rows_is_accepted() -> None:
    parsed = parse(make_csv(20))

    assert parsed.valid
    assert parsed.total_rows == 20


def test_duplicate_hospital_is_a_warning_not_an_error() -> None:
    parsed = parse("name,address\nA,1 St\nB,2 St\na , 1 st\n")

    assert parsed.valid
    assert parsed.warnings == [Issue("Same hospital as row 1.", row=3, line=4)]


# --- Rejected files -------------------------------------------------------------------------


def test_one_row_over_the_limit_is_rejected() -> None:
    parsed = parse(make_csv(21))

    assert not parsed.valid
    assert parsed.errors == [Issue("File has 21 hospital rows; the limit is 20.")]


def test_missing_required_values_report_row_line_and_field() -> None:
    parsed = parse("name,address\n,1 St\nB,\nC,3 St\n")

    assert parsed.errors == [
        Issue("name is required.", row=1, line=2, field="name"),
        Issue("address is required.", row=2, line=3, field="address"),
    ]
    assert [r.name for r in parsed.rows] == ["C"]


def test_row_with_only_a_name_misses_address() -> None:
    parsed = parse("City Hospital\n")

    assert parsed.errors == [Issue("address is required.", row=1, line=1, field="address")]


def test_too_many_columns() -> None:
    parsed = parse("name,address\nA,1 St,555-0101\n")

    assert parsed.errors == [Issue("Too many columns; expected name,address.", row=1, line=2)]


def test_value_too_long() -> None:
    parsed = parse(f"name,address\n{'x' * 256},1 St\n")

    assert parsed.errors[0].message == "name is longer than 255 characters."


def test_all_problems_reported_together() -> None:
    lines = ["name,address"] + [",x"] * 21
    parsed = parse("\n".join(lines))

    assert len(parsed.errors) == 22  # the row limit plus one error per row


@pytest.mark.parametrize(
    ("header", "message"),
    [
        ("name,addr", "Unknown column(s): addr."),
        ("name,address,name", "Duplicate column(s): name."),
        ("name,phone", "Missing required column(s): address."),
    ],
)
def test_bad_header(header: str, message: str) -> None:
    parsed = parse(f"{header}\nA,1 St\n")

    assert Issue(message, line=1) in parsed.errors


@pytest.mark.parametrize("text", ["", "\n\n", " , \n", "name,address,phone\n"])
def test_no_hospital_rows(text: str) -> None:
    parsed = parse(text)

    assert parsed.errors == [Issue("File has no hospital rows.")]


def test_not_utf8() -> None:
    parsed = parse("name,address\nCaf\xe9,1 St\n".encode("latin-1"))

    assert parsed.errors == [Issue("File must be UTF-8 encoded text.")]


def test_malformed_quoting() -> None:
    parsed = parse('name,address\nA,"1 St\n')

    assert not parsed.valid
    assert parsed.errors[0].message.startswith("File is not valid CSV")
