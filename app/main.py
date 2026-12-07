from fastapi import FastAPI

from app.api import bulk, health


def create_app() -> FastAPI:
    app = FastAPI(
        title="Hospital Bulk Processing API",
        version="0.1.0",
        description=(
            "Uploads a CSV of up to 20 hospitals, creates them through the Hospital Directory "
            "API under one batch ID, and activates the batch once every row has been created."
        ),
    )
    app.include_router(health.router)
    app.include_router(bulk.router)
    return app


app = create_app()
