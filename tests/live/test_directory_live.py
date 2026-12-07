"""Against the real Hospital Directory API. Run with `make test-live`; cleans up after itself."""

from uuid import uuid4

import pytest

from app.clients.directory import DirectoryClient
from app.config import Settings
from app.services.csv_parser import HospitalRow

pytestmark = pytest.mark.live


async def test_create_list_activate_delete_cycle() -> None:
    client = DirectoryClient.from_settings(Settings(_env_file=None))
    batch_id = uuid4()
    try:
        created = await client.create_hospital(
            HospitalRow(1, "Live Test Hospital", "1 Test St", "555-0100"), batch_id
        )
        assert created.creation_batch_id == batch_id
        assert created.active is False

        listed = await client.list_batch(batch_id)
        assert [h.id for h in listed] == [created.id]

        assert await client.activate_batch(batch_id) == 1
        assert all(h.active for h in await client.list_batch(batch_id))
    finally:
        assert await client.delete_batch(batch_id) == 1
        assert await client.list_batch(batch_id) == []
        await client.aclose()
