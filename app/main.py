from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from app.api import bulk, health
from app.api.middleware import log_requests
from app.clients.directory import DirectoryClient
from app.config import get_settings
from app.logs import configure_logging
from app.services.jobs import InMemoryJobStore, JobRunner


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Objects shared by every request: one upstream client (one connection pool, one global
    limit), the job store, and the runner for background jobs."""
    settings = get_settings()
    configure_logging(settings.log_level)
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
        version="1.0.0",
        description=(
            "Uploads a CSV of up to 20 hospitals, creates them through the Hospital Directory "
            "API under one batch ID, and activates the batch once every row has been created."
        ),
        lifespan=lifespan,
    )
    app.middleware("http")(log_requests)
    app.include_router(health.router)
    app.include_router(bulk.router)

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse("/docs")

    return app


app = create_app()
