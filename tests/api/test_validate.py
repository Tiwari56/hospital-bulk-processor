from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from tests.conftest import make_csv

URL = "/hospitals/bulk/validate"


def upload(
    client: TestClient,
    data: bytes,
    filename: str = "hospitals.csv",
    content_type: str = "text/csv",
) -> dict[str, Any]:
    response = client.post(URL, files={"file": (filename, data, content_type)})
    return {"status": response.status_code, "body": response.json()}


def test_valid_file(client: TestClient) -> None:
    result = upload(client, b"name,address,phone\nCity Hospital,1 Main St,555-0101\n")

    assert result["status"] == 200
    assert result["body"] == {
        "valid": True,
        "total_rows": 1,
        "hospitals": [
            {"row": 1, "name": "City Hospital", "address": "1 Main St", "phone": "555-0101"}
        ],
        "errors": [],
        "warnings": [],
    }


def test_content_problems_are_a_200_report(client: TestClient) -> None:
    result = upload(client, b"name,address\n,1 St\n")

    assert result["status"] == 200
    assert result["body"]["valid"] is False
    assert result["body"]["errors"] == [
        {"message": "name is required.", "row": 1, "line": 2, "field": "name"}
    ]


def test_over_row_limit(client: TestClient) -> None:
    result = upload(client, make_csv(21))

    assert result["body"]["valid"] is False
    assert result["body"]["total_rows"] == 21


def test_csv_name_accepted_with_generic_content_type(client: TestClient) -> None:
    """curl -F file=@x.csv sends application/octet-stream."""
    result = upload(client, make_csv(1), content_type="application/octet-stream")

    assert result["status"] == 200


def test_not_a_csv_is_415(client: TestClient) -> None:
    result = upload(client, b"\x89PNG", filename="logo.png", content_type="image/png")

    assert result["status"] == 415
    assert result["body"] == {"detail": "Upload a .csv file."}


def test_too_large_is_413(client: TestClient, settings: Settings) -> None:
    settings.max_upload_bytes = 100

    result = upload(client, make_csv(10))

    assert result["status"] == 413


def test_row_limit_comes_from_settings(client: TestClient, settings: Settings) -> None:
    settings.max_rows = 2

    result = upload(client, make_csv(3))

    assert result["body"]["errors"][0]["message"] == "File has 3 hospital rows; the limit is 2."


def test_missing_file_field_is_422(client: TestClient) -> None:
    response = client.post(URL, data={"other": "x"})

    assert response.status_code == 422
