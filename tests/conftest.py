from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import create_app


@pytest.fixture
def settings() -> Settings:
    """Default settings; a test may change fields before using `client`."""
    return Settings(_env_file=None)


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    with TestClient(app) as c:
        yield c


def make_csv(rows: int, *, header: bool = True) -> bytes:
    """A valid CSV with the given number of hospital rows."""
    lines = ["name,address,phone"] if header else []
    lines += [f"Hospital {i},{i} Main St,555-01{i:02d}" for i in range(1, rows + 1)]
    return ("\n".join(lines) + "\n").encode()
