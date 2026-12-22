from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def readiness(db: AsyncSession = Depends(get_db)) -> dict[str, object]:
    await db.execute(text("SELECT 1"))
    settings = get_settings()
    missing = settings.missing_azure_ai_settings()
    return {
        "status": "ready",
        "azure_ai_configured": len(missing) == 0,
        "missing_azure_settings": missing,
    }

