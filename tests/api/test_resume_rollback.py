"""POST /hospitals/bulk/{batch_id}/resume and DELETE /hospitals/bulk/{batch_id}."""

from fastapi.testclient import TestClient

from tests.api.conftest import URL, Body, post_csv, wait_until_done
from tests.conftest import make_csv
from tests.fakes import FakeDirectory, rejected

UNKNOWN = "550e8400-e29b-41d4-a716-446655440000"


def failed_upload(client: TestClient, directory: FakeDirectory) -> Body:
    """An upload of 3 rows whose second row failed with a transient error."""
    directory.reject["Hospital 2"] = rejected("Upstream HTTP 503", status=503)
    _, body = post_csv(client, make_csv(3))
    assert body["status"] == "partially_failed"
    directory.reject.clear()
    return body


# --- Resume ---------------------------------------------------------------------------------


def test_resume_retries_only_failed_rows_then_activates(
    client: TestClient, directory: FakeDirectory
) -> None:
    upload = failed_upload(client, directory)

    response = client.post(f"{URL}/{upload['batch_id']}/resume")

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "completed"
    assert body["batch_activated"] is True
    assert body["batch_id"] == upload["batch_id"]
    assert directory.create_calls == ["Hospital 1", "Hospital 2", "Hospital 3", "Hospital 2"]
    ids_before = [h["hospital_id"] for h in upload["hospitals"]]
    ids_after = [h["hospital_id"] for h in body["hospitals"]]
    assert (ids_after[0], ids_after[2]) == (ids_before[0], ids_before[2])  # created rows kept
    assert len(directory.hospitals) == 3


def test_resume_in_async_mode(client: TestClient, directory: FakeDirectory) -> None:
    upload = failed_upload(client, directory)

    response = client.post(f"{URL}/{upload['batch_id']}/resume?mode=async")

    assert response.status_code == 202
    assert response.json()["status"] == "processing"
    assert wait_until_done(client, response.json()["status_url"])["status"] == "completed"


def test_resume_after_activation_failure_creates_nothing_new(
    client: TestClient, directory: FakeDirectory
) -> None:
    directory.activate_error = rejected("Upstream HTTP 503", status=503)
    _, upload = post_csv(client, make_csv(2))
    assert upload["status"] == "activation_failed"
    directory.activate_error = None

    body = client.post(f"{URL}/{upload['batch_id']}/resume").json()

    assert body["status"] == "completed"
    assert len(directory.create_calls) == 2


def test_resume_completed_upload_is_409(client: TestClient, directory: FakeDirectory) -> None:
    _, upload = post_csv(client, make_csv(1))

    response = client.post(f"{URL}/{upload['batch_id']}/resume")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "This upload is already completed; there is nothing to resume."
    )


def test_resume_while_processing_is_409(client: TestClient, directory: FakeDirectory) -> None:
    directory.delay = 0.3
    _, accepted = post_csv(client, make_csv(1), mode="async")

    response = client.post(f"{URL}/{accepted['batch_id']}/resume")

    assert response.status_code == 409
    assert "being processed" in response.json()["detail"]
    wait_until_done(client, accepted["status_url"])
    assert directory.create_calls == ["Hospital 1"]


def test_second_resume_while_first_runs_is_409(
    client: TestClient, directory: FakeDirectory
) -> None:
    upload = failed_upload(client, directory)
    directory.delay = 0.3

    first = client.post(f"{URL}/{upload['batch_id']}/resume?mode=async")
    second = client.post(f"{URL}/{upload['batch_id']}/resume")

    assert (first.status_code, second.status_code) == (202, 409)
    wait_until_done(client, first.json()["status_url"])
    assert directory.create_calls.count("Hospital 2") == 2  # first try + one resume


def test_resume_unknown_batch_is_404(client: TestClient) -> None:
    assert client.post(f"{URL}/{UNKNOWN}/resume").status_code == 404


# --- Rollback -------------------------------------------------------------------------------


def test_rollback_deletes_the_batch(client: TestClient, directory: FakeDirectory) -> None:
    _, upload = post_csv(client, make_csv(3))

    response = client.delete(f"{URL}/{upload['batch_id']}")

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "rolled_back"
    assert body["batch_activated"] is False
    assert body["processed_hospitals"] == 0
    assert {h["status"] for h in body["hospitals"]} == {"rolled_back"}
    assert directory.hospitals == []
    assert client.get(f"{URL}/{upload['batch_id']}").json()["status"] == "rolled_back"


def test_rollback_of_partial_upload(client: TestClient, directory: FakeDirectory) -> None:
    upload = failed_upload(client, directory)

    body = client.delete(f"{URL}/{upload['batch_id']}").json()

    assert body["status"] == "rolled_back"
    assert directory.hospitals == []


def test_rollback_is_safe_to_repeat(client: TestClient, directory: FakeDirectory) -> None:
    _, upload = post_csv(client, make_csv(2))
    client.delete(f"{URL}/{upload['batch_id']}")

    response = client.delete(f"{URL}/{upload['batch_id']}")

    assert response.status_code == 200
    assert response.json()["status"] == "rolled_back"
    assert response.json()["warnings"] == []


def test_resume_after_rollback_is_409(client: TestClient, directory: FakeDirectory) -> None:
    _, upload = post_csv(client, make_csv(1))
    client.delete(f"{URL}/{upload['batch_id']}")

    response = client.post(f"{URL}/{upload['batch_id']}/resume")

    assert response.status_code == 409
    assert "rolled back" in response.json()["detail"]


def test_rollback_while_processing_is_409(client: TestClient, directory: FakeDirectory) -> None:
    directory.delay = 0.3
    _, accepted = post_csv(client, make_csv(1), mode="async")

    response = client.delete(f"{URL}/{accepted['batch_id']}")

    assert response.status_code == 409
    wait_until_done(client, accepted["status_url"])
    assert directory.delete_calls == 0


def test_rollback_upstream_failure_is_502_and_keeps_status(
    client: TestClient, directory: FakeDirectory
) -> None:
    _, upload = post_csv(client, make_csv(1))
    directory.delete_error = rejected("Upstream HTTP 503", status=503)

    response = client.delete(f"{URL}/{upload['batch_id']}")

    assert response.status_code == 502
    assert response.json()["detail"] == "Could not delete the batch: Upstream HTTP 503"
    assert client.get(f"{URL}/{upload['batch_id']}").json()["status"] == "completed"


def test_rollback_unknown_batch_is_404(client: TestClient) -> None:
    assert client.delete(f"{URL}/{UNKNOWN}").status_code == 404
