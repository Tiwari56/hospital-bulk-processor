import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_directory
from tests.fakes import FakeDirectory

URL = "/hospitals/bulk"
Body = dict[str, Any]


@pytest.fixture
def directory(client: TestClient) -> Iterator[FakeDirectory]:
    """Swap the real upstream client for the in-memory fake."""
    fake = FakeDirectory()
    client.app.dependency_overrides[get_directory] = lambda: fake  # type: ignore[attr-defined]
    yield fake


def post_csv(client: TestClient, data: bytes, *, mode: str = "sync") -> tuple[int, Body]:
    response = client.post(
        f"{URL}?mode={mode}", files={"file": ("hospitals.csv", data, "text/csv")}
    )
    return response.status_code, response.json()


def wait_until_done(client: TestClient, url: str, timeout: float = 3.0) -> Body:
    """Poll a status URL until the upload is no longer running."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body: Body = client.get(url).json()
        if body["status"] not in ("processing", "rolling_back"):
            return body
        time.sleep(0.02)
    raise AssertionError("job did not finish")
