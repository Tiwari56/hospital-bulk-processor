from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_directory
from tests.conftest import make_csv
from tests.fakes import FakeDirectory, rejected

URL = "/hospitals/bulk"


@pytest.fixture
def directory(client: TestClient) -> Iterator[FakeDirectory]:
    fake = FakeDirectory()
    client.app.dependency_overrides[get_directory] = lambda: fake  # type: ignore[attr-defined]
    yield fake


def post_csv(client: TestClient, data: bytes) -> tuple[int, dict]:  # type: ignore[type-arg]
    response = client.post(URL, files={"file": ("hospitals.csv", data, "text/csv")})
    return response.status_code, response.json()


def test_creates_and_activates_batch(client: TestClient, directory: FakeDirectory) -> None:
    status, body = post_csv(client, b"name,address,phone\nCity Hospital,1 Main St,555-0101\n")

    assert status == 200
    assert body["status"] == "completed"
    assert body["batch_activated"] is True
    assert (body["total_hospitals"], body["processed_hospitals"], body["failed_hospitals"]) == (
        1,
        1,
        0,
    )
    assert isinstance(body["processing_time_seconds"], float)
    assert body["hospitals"] == [
        {
            "row": 1,
            "hospital_id": directory.hospitals[0].id,
            "name": "City Hospital",
            "status": "created_and_activated",
            "error": None,
        }
    ]
    assert str(directory.hospitals[0].creation_batch_id) == body["batch_id"]


def test_response_has_every_field_of_the_brief(
    client: TestClient, directory: FakeDirectory
) -> None:
    _, body = post_csv(client, make_csv(3))

    brief_fields = {
        "batch_id",
        "total_hospitals",
        "processed_hospitals",
        "failed_hospitals",
        "processing_time_seconds",
        "batch_activated",
        "hospitals",
    }
    assert brief_fields <= body.keys()
    assert {"row", "hospital_id", "name", "status"} <= body["hospitals"][0].keys()


def test_invalid_csv_is_422_and_nothing_is_created(
    client: TestClient, directory: FakeDirectory
) -> None:
    status, body = post_csv(client, make_csv(21))

    assert status == 422
    assert body["valid"] is False
    assert body["errors"][0]["message"] == "File has 21 hospital rows; the limit is 20."
    assert directory.create_calls == []


def test_partial_failure_is_reported_not_activated(
    client: TestClient, directory: FakeDirectory
) -> None:
    directory.reject["Hospital 2"] = rejected("Upstream HTTP 422: bad")

    status, body = post_csv(client, make_csv(3))

    assert status == 200
    assert body["status"] == "partially_failed"
    assert body["batch_activated"] is False
    assert [h["status"] for h in body["hospitals"]] == ["created", "failed", "created"]
    assert body["hospitals"][1]["error"] == "Upstream HTTP 422: bad"


def test_csv_warnings_are_passed_through(client: TestClient, directory: FakeDirectory) -> None:
    _, body = post_csv(client, b"name,address\nA,1 St\nA,1 St\n")

    assert body["warnings"] == ["Row 2: Same hospital as row 1."]


def test_not_a_csv_is_415(client: TestClient, directory: FakeDirectory) -> None:
    response = client.post(URL, files={"file": ("x.png", b"\x89PNG", "image/png")})

    assert response.status_code == 415
