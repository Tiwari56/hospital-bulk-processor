from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, File, HTTPException, Request, UploadFile

from app.clients.directory import DirectoryClient
from app.config import Settings, get_settings
from app.services.jobs import JobRunner, JobStore
from app.services.processor import BulkProcessor

SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_directory(request: Request) -> DirectoryClient:
    """The shared upstream client created in the app lifespan."""
    client: DirectoryClient = request.app.state.directory
    return client


DirectoryDep = Annotated[DirectoryClient, Depends(get_directory)]


def get_processor(directory: DirectoryDep, settings: SettingsDep) -> BulkProcessor:
    return BulkProcessor(directory, job_concurrency=settings.job_concurrency)


ProcessorDep = Annotated[BulkProcessor, Depends(get_processor)]


def get_job_store(request: Request) -> JobStore:
    store: JobStore = request.app.state.jobs
    return store


JobStoreDep = Annotated[JobStore, Depends(get_job_store)]


def get_runner(request: Request) -> JobRunner:
    runner: JobRunner = request.app.state.runner
    return runner


RunnerDep = Annotated[JobRunner, Depends(get_runner)]

# Browsers send text/csv; Excel on Windows sends application/vnd.ms-excel; curl sends
# application/octet-stream, so a .csv file name is accepted whatever the content type.
CSV_CONTENT_TYPES = {"text/csv", "application/csv", "text/plain", "application/vnd.ms-excel"}


async def read_csv_upload(
    file: Annotated[UploadFile, File(description="CSV with columns name,address,phone.")],
    settings: SettingsDep,
) -> bytes:
    """Check the upload is a CSV within the size limit and return its bytes."""
    filename = (file.filename or "").lower()
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if not filename.endswith(".csv") and content_type not in CSV_CONTENT_TYPES:
        raise HTTPException(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Upload a .csv file.")

    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            f"File is larger than {settings.max_upload_bytes} bytes.",
        )
    return data


CsvUpload = Annotated[bytes, Depends(read_csv_upload)]
