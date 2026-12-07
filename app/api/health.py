from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    """Liveness check used by Render and Docker. Does not call the upstream API."""
    return {"status": "ok"}
