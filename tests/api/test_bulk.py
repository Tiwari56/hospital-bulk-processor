import time
from collections.abc import Iterator
from typing import Any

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


# --- Async mode and the status endpoint ----------------------------------------------------


def wait_until_done(client: TestClient, url: str, timeout: float = 3.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body: dict[str, Any] = client.get(url).json()
        if body["status"] != "processing":
            return body
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_async_mode_returns_202_then_status_url_shows_result(
    client: TestClient, directory: FakeDirectory
) -> None:
    directory.delay = 0.2
    started = time.perf_counter()

    response = client.post(f"{URL}?mode=async", files={"file": ("h.csv", make_csv(3), "text/csv")})

    assert time.perf_counter() - started < 0.2  # did not wait for the rows
    assert response.status_code == 202
    accepted = response.json()
    assert accepted["status"] == "processing"
    assert accepted["total_hospitals"] == 3
    assert accepted["status_url"] == f"http://testserver{URL}/{accepted['batch_id']}"
    assert response.headers["location"] == accepted["status_url"]

    body = wait_until_done(client, accepted["status_url"])
    assert body["batch_id"] == accepted["batch_id"]
    assert body["status"] == "completed"
    assert body["batch_activated"] is True
    assert body["processed_hospitals"] == 3


def test_status_shows_progress_while_processing(
    client: TestClient, directory: FakeDirectory
) -> None:
    directory.delay = 0.3
    accepted = client.post(
        f"{URL}?mode=async", files={"file": ("h.csv", make_csv(2), "text/csv")}
    ).json()
    time.sleep(0.1)

    body = client.get(accepted["status_url"]).json()

    assert body["status"] == "processing"
    assert body["processed_hospitals"] == 0
    assert [h["status"] for h in body["hospitals"]] == ["pending", "pending"]
    assert body["processing_time_seconds"] > 0
    wait_until_done(client, accepted["status_url"])


def test_async_mode_still_rejects_invalid_csv_up_front(
    client: TestClient, directory: FakeDirectory
) -> None:
    response = client.post(f"{URL}?mode=async", files={"file": ("h.csv", make_csv(21), "text/csv")})

    assert response.status_code == 422
    assert directory.create_calls == []


def test_async_mode_reports_csv_warnings(client: TestClient, directory: FakeDirectory) -> None:
    response = client.post(
        f"{URL}?mode=async",
        files={"file": ("h.csv", b"name,address\nA,1 St\nA,1 St\n", "text/csv")},
    )

    assert response.json()["warnings"] == ["Row 2: Same hospital as row 1."]
    wait_until_done(client, response.json()["status_url"])


def test_sync_upload_can_be_fetched_again(client: TestClient, directory: FakeDirectory) -> None:
    _, posted = post_csv(client, make_csv(2))

    fetched = client.get(f"{URL}/{posted['batch_id']}").json()

    assert fetched == posted


def test_unknown_batch_is_404(client: TestClient) -> None:
    response = client.get(f"{URL}/550e8400-e29b-41d4-a716-446655440000")

    assert response.status_code == 404
    assert "kept in memory" in response.json()["detail"]


def test_batch_id_must_be_a_uuid(client: TestClient) -> None:
    assert client.get(f"{URL}/not-a-uuid").status_code == 422


def test_unknown_mode_is_rejected(client: TestClient, directory: FakeDirectory) -> None:
    response = client.post(f"{URL}?mode=later", files={"file": ("h.csv", make_csv(1), "text/csv")})

    assert response.status_code == 422
    assert directory.create_calls == []
