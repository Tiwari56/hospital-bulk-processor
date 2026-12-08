from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import bulk, health
from app.clients.directory import DirectoryClient
from app.config import get_settings
from app.services.jobs import InMemoryJobStore, JobRunner


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Objects shared by every request: one upstream client (one connection pool, one global
    limit), the job store, and the runner for background jobs."""
    settings = get_settings()
    app.state.directory = DirectoryClient.from_settings(settings)
    app.state.jobs = InMemoryJobStore(max_jobs=settings.max_stored_jobs)
    app.state.runner = JobRunner()
    try:
        yield
    finally:
        await app.state.runner.aclose(grace_seconds=settings.shutdown_grace_seconds)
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
