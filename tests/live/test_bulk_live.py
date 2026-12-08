"""End to end against the real Hospital Directory API. Run with `make test-live`."""

from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.clients.directory import DirectoryClient
from app.config import Settings
from app.main import create_app

pytestmark = pytest.mark.live

CSV = b"""name,address,phone
Live Bulk Hospital A,1 Test St,555-0101
Live Bulk Hospital B,2 Test St,
Live Bulk Hospital C,"3 Test St, Suite 1",555-0103
"""


async def test_bulk_upload_creates_and_activates_then_cleans_up() -> None:
    with TestClient(create_app()) as client:
        response = client.post("/hospitals/bulk", files={"file": ("h.csv", CSV, "text/csv")})
    body = response.json()
    directory = DirectoryClient.from_settings(Settings(_env_file=None))
    try:
        assert response.status_code == 200, body
        assert body["status"] == "completed"
        assert body["batch_activated"] is True
        assert body["processing_time_seconds"] < 15  # parallel: one round of ~5.5 s calls
        hospitals = await directory.list_batch(UUID(body["batch_id"]))
        assert sorted(h.id for h in hospitals) == sorted(
            h["hospital_id"] for h in body["hospitals"]
        )
        assert all(h.active for h in hospitals)
    finally:
        if "batch_id" in body:
            await directory.delete_batch(UUID(body["batch_id"]))
        await directory.aclose()
