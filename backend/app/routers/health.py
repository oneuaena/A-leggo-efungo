from fastapi import APIRouter

from app.clock import now_iso
from app.config import get_settings

router = APIRouter()


@router.get("/health")
def health() -> dict:
    settings = get_settings()
    return {
        "status": "ok",
        "llm_configured": settings.llm_configured,
        "time": now_iso(),
        "service": "aleggo-efango",
    }
