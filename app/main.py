from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import bulk, health
from app.clients.directory import DirectoryClient
from app.config import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """One upstream client (one connection pool, one global limit) for the app's lifetime."""
    app.state.directory = DirectoryClient.from_settings(get_settings())
    try:
        yield
    finally:
        await app.state.directory.aclose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Hospital Bulk Processing API",
        version="0.1.0",
        description=(
            "Uploads a CSV of up to 20 hospitals, creates them through the Hospital Directory "
            "API under one batch ID, and activates the batch once every row has been created."
        ),
        lifespan=lifespan,
    )
    app.include_router(health.router)
    app.include_router(bulk.router)
    return app


app = create_app()
