from fastapi import APIRouter, BackgroundTasks, Header, HTTPException
from app.core.config import settings
from app.core.scheduler import scheduled_environmental_ingestion

router = APIRouter()


@router.post("/ingest")
async def trigger_scheduled_ingestion(
    background_tasks: BackgroundTasks,
    x_cron_secret: str = Header(default=""),
):
    if not settings.CRON_SECRET or x_cron_secret != settings.CRON_SECRET:
        raise HTTPException(status_code=401, detail="Invalid cron secret.")

    background_tasks.add_task(scheduled_environmental_ingestion)
    return {
        "status": "accepted",
        "message": "Ingestion and 168h ML forecast scheduled in background.",
    }