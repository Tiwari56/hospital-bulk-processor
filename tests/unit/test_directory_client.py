import asyncio
import json
from collections.abc import AsyncIterator
from uuid import UUID

import httpx
import pytest
import respx

from app.clients.directory import DirectoryClient, UpstreamError, retry_delay
from app.services.csv_parser import HospitalRow

BASE = "https://directory.test"
BATCH = UUID("550e8400-e29b-41d4-a716-446655440000")
ROW = HospitalRow(1, "City Hospital", "1 Main St", None)


def hospital_json(id_: int = 101, *, active: bool = False) -> dict[str, object]:
    return {
        "id": id_,
        "name": "City Hospital",
        "address": "1 Main St",
        "phone": None,
        "creation_batch_id": str(BATCH),
        "active": active,
        "created_at": "2026-12-08T10:30:00",
    }


@pytest.fixture
async def mock() -> AsyncIterator[respx.MockRouter]:
    with respx.mock(base_url=BASE, assert_all_called=False) as router:
        yield router


@pytest.fixture
async def client() -> AsyncIterator[DirectoryClient]:
    async def no_sleep(_: float) -> None:
        return None

    c = DirectoryClient(httpx.AsyncClient(base_url=BASE), max_attempts=3, sleep=no_sleep)
    yield c
    await c.aclose()


# --- Happy paths ----------------------------------------------------------------------------


async def test_create_sends_row_with_batch_id(
    mock: respx.MockRouter, client: DirectoryClient
) -> None:
    route = mock.post("/hospitals/").respond(200, json=hospital_json())

    hospital = await client.create_hospital(ROW, BATCH)

    assert hospital.id == 101
    assert hospital.active is False
    assert json.loads(route.calls.last.request.content) == {
        "name": "City Hospital",
        "address": "1 Main St",
        "phone": None,
        "creation_batch_id": str(BATCH),
    }


async def test_activate_returns_count(mock: respx.MockRouter, client: DirectoryClient) -> None:
    mock.patch(f"/hospitals/batch/{BATCH}/activate").respond(
        200, json={"activated_count": 2, "message": "Activated 2 hospital(s)"}
    )

    assert await client.activate_batch(BATCH) == 2


async def test_delete_and_list_treat_404_as_empty(
    mock: respx.MockRouter, client: DirectoryClient
) -> None:
    not_found = {"detail": "No hospitals found with the specified batch ID"}
    mock.delete(f"/hospitals/batch/{BATCH}").respond(404, json=not_found)
    mock.get(f"/hospitals/batch/{BATCH}").respond(404, json=not_found)

    assert await client.delete_batch(BATCH) == 0
    assert await client.list_batch(BATCH) == []


async def test_list_batch_parses_hospitals(mock: respx.MockRouter, client: DirectoryClient) -> None:
    mock.get(f"/hospitals/batch/{BATCH}").respond(200, json=[hospital_json(1), hospital_json(2)])

    assert [h.id for h in await client.list_batch(BATCH)] == [1, 2]


# --- Retries --------------------------------------------------------------------------------


async def test_create_retries_when_request_never_reached_server(
    mock: respx.MockRouter, client: DirectoryClient
) -> None:
    route = mock.post("/hospitals/").mock(
        side_effect=[httpx.ConnectError("refused"), httpx.Response(200, json=hospital_json())]
    )

    assert (await client.create_hospital(ROW, BATCH)).id == 101
    assert route.call_count == 2


@pytest.mark.parametrize("status", [429, 502, 503, 504])
async def test_create_retries_proxy_statuses(
    mock: respx.MockRouter, client: DirectoryClient, status: int
) -> None:
    route = mock.post("/hospitals/").mock(
        side_effect=[httpx.Response(status), httpx.Response(200, json=hospital_json())]
    )

    await client.create_hospital(ROW, BATCH)

    assert route.call_count == 2


async def test_gives_up_after_max_attempts(mock: respx.MockRouter, client: DirectoryClient) -> None:
    route = mock.post("/hospitals/").respond(503)

    with pytest.raises(UpstreamError) as err:
        await client.create_hospital(ROW, BATCH)

    assert route.call_count == 3
    assert (err.value.status_code, err.value.attempts, err.value.maybe_created) == (503, 3, False)


async def test_connect_errors_exhausted(mock: respx.MockRouter, client: DirectoryClient) -> None:
    mock.post("/hospitals/").mock(side_effect=httpx.ConnectError("refused"))

    with pytest.raises(UpstreamError) as err:
        await client.create_hospital(ROW, BATCH)

    assert err.value.attempts == 3
    assert err.value.maybe_created is False


async def test_validation_error_is_not_retried(
    mock: respx.MockRouter, client: DirectoryClient
) -> None:
    detail = [{"loc": ["body", "name"], "msg": "String should have at least 1 character"}]
    route = mock.post("/hospitals/").respond(422, json={"detail": detail})

    with pytest.raises(UpstreamError) as err:
        await client.create_hospital(ROW, BATCH)

    assert route.call_count == 1
    assert err.value.status_code == 422
    assert err.value.message == (
        "Upstream rejected the hospital (name: String should have at least 1 character)"
    )


@pytest.mark.parametrize(
    "outcome", [httpx.ReadTimeout("slow"), httpx.Response(500, text="boom")], ids=["timeout", "500"]
)
async def test_create_is_not_retried_when_it_may_have_succeeded(
    mock: respx.MockRouter, client: DirectoryClient, outcome: Exception | httpx.Response
) -> None:
    route = mock.post("/hospitals/").mock(side_effect=[outcome])

    with pytest.raises(UpstreamError) as err:
        await client.create_hospital(ROW, BATCH)

    assert route.call_count == 1
    assert err.value.maybe_created is True


@pytest.mark.parametrize(
    "outcome", [httpx.ReadTimeout("slow"), httpx.Response(500)], ids=["timeout", "500"]
)
async def test_activate_is_retried_because_it_is_idempotent(
    mock: respx.MockRouter, client: DirectoryClient, outcome: Exception | httpx.Response
) -> None:
    route = mock.patch(f"/hospitals/batch/{BATCH}/activate").mock(
        side_effect=[outcome, httpx.Response(200, json={"activated_count": 3})]
    )

    assert await client.activate_batch(BATCH) == 3
    assert route.call_count == 2


async def test_activate_unknown_batch_is_an_error(
    mock: respx.MockRouter, client: DirectoryClient
) -> None:
    mock.patch(f"/hospitals/batch/{BATCH}/activate").respond(
        404, json={"detail": "No hospitals found with the specified batch ID"}
    )

    with pytest.raises(UpstreamError) as err:
        await client.activate_batch(BATCH)

    assert err.value.message == "Upstream HTTP 404: No hospitals found with the specified batch ID"


# --- Backoff and limits ---------------------------------------------------------------------


def test_backoff_doubles_with_jitter() -> None:
    assert 0.5 <= retry_delay(1, 0.5) <= 1.0
    assert 1.0 <= retry_delay(2, 0.5) <= 1.5
    assert 2.0 <= retry_delay(3, 0.5) <= 2.5


def test_retry_after_header_wins_and_is_capped() -> None:
    assert retry_delay(1, 0.5, httpx.Response(429, headers={"Retry-After": "3"})) == 3.0
    assert retry_delay(1, 0.5, httpx.Response(429, headers={"Retry-After": "120"})) == 10.0


async def test_waits_between_retries(mock: respx.MockRouter) -> None:
    waits: list[float] = []

    async def record(seconds: float) -> None:
        waits.append(seconds)

    client = DirectoryClient(httpx.AsyncClient(base_url=BASE), sleep=record)
    mock.post("/hospitals/").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(200, json=hospital_json()),
        ]
    )

    await client.create_hospital(ROW, BATCH)

    assert waits == [2.0]
    await client.aclose()


async def test_global_limit_caps_calls_in_flight(mock: respx.MockRouter) -> None:
    in_flight = peak = 0

    async def slow_create(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return httpx.Response(200, json=hospital_json())

    mock.post("/hospitals/").mock(side_effect=slow_create)
    client = DirectoryClient(httpx.AsyncClient(base_url=BASE), max_in_flight=3)

    await asyncio.gather(*(client.create_hospital(ROW, BATCH) for _ in range(10)))

    assert peak == 3
    await client.aclose()
