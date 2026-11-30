from fastapi import APIRouter
from sqlalchemy import text

from app.core.config import settings
from app.core.deps import DbSession

router = APIRouter(tags=["health"])


@router.get("/health")
def health(db: DbSession) -> dict:
    """Is the API up, and can it reach the database?"""
    try:
        db.execute(text("SELECT 1"))
        database = "ok"
    except Exception as exc:  # report, don't crash: this endpoint is for diagnosis
        database = f"error: {type(exc).__name__}"
    return {
        "status": "ok",
        "app": settings.app_name,
        "environment": settings.environment,
        "database": database,
    }
