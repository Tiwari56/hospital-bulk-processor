import logging

import pytest
from fastapi.testclient import TestClient


def test_response_carries_a_new_request_id(client: TestClient) -> None:
    response = client.get("/health")

    assert len(response.headers["x-request-id"]) == 32


def test_callers_request_id_is_echoed_and_capped(client: TestClient) -> None:
    assert client.get("/health", headers={"X-Request-ID": "abc"}).headers["x-request-id"] == "abc"
    long_id = "x" * 200
    echoed = client.get("/health", headers={"X-Request-ID": long_id}).headers["x-request-id"]
    assert echoed == "x" * 64


def test_each_request_is_logged_once(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="app.request"):
        client.get("/hospitals/bulk/550e8400-e29b-41d4-a716-446655440000")

    [entry] = [r for r in caplog.records if r.name == "app.request"]
    assert (entry.method, entry.status) == ("GET", 404)  # type: ignore[attr-defined]
    assert entry.duration_ms >= 0  # type: ignore[attr-defined]


def test_health_checks_are_not_logged_at_info(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.request"):
        client.get("/health")

    assert not [r for r in caplog.records if r.name == "app.request"]


def test_root_redirects_to_docs(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == "/docs"
