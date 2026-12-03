"""MongoDB-backed ingestion job queue.

The chat process only enqueues jobs; a dedicated worker process
(``python -m app.ingestion.worker``) claims and runs them. This keeps the
expensive ingestion out of the request-serving workers and adds no new
dependency beyond the MongoDB driver already used by the app.
"""
import logging
from datetime import datetime, timezone
from typing import Any

from pymongo import ReturnDocument

from app.mongodb.client import get_database

logger = logging.getLogger(__name__)

JOBS_COLLECTION = "ingestion_jobs"
ACTIVE_STATUSES = ("queued", "running")


async def ensure_job_indexes() -> None:
    """Create the index used by the worker to claim the oldest queued job."""
    try:
        db = get_database()
        await db[JOBS_COLLECTION].create_index([("status", 1), ("created_at", 1)])
    except Exception:
        logger.debug("ingestion job index init failed", exc_info=True)


async def has_active_job() -> bool:
    db = get_database()
    active = await db[JOBS_COLLECTION].find_one(
        {"status": {"$in": list(ACTIVE_STATUSES)}}
    )
    return active is not None


async def enqueue_ingestion_job(tenant_id: str, full_reindex: bool = False) -> str | None:
    """Insert a queued job. Returns ``None`` when a job is already active."""
    db = get_database()
    collection = db[JOBS_COLLECTION]
    if await has_active_job():
        return None

    now = datetime.now(timezone.utc)
    result = await collection.insert_one({
        "tenant_id": tenant_id,
        "full_reindex": bool(full_reindex),
        "status": "queued",
        "created_at": now,
        "started_at": None,
        "finished_at": None,
        "result": None,
        "error": None,
    })
    return str(result.inserted_id)


async def claim_next_job() -> dict[str, Any] | None:
    """Atomically move the oldest queued job to ``running``."""
    db = get_database()
    return await db[JOBS_COLLECTION].find_one_and_update(
        {"status": "queued"},
        {"$set": {"status": "running", "started_at": datetime.now(timezone.utc)}},
        sort=[("created_at", 1)],
        return_document=ReturnDocument.AFTER,
    )


async def finish_job(job_id: Any, *, result: dict | None = None, error: str | None = None) -> None:
    db = get_database()
    await db[JOBS_COLLECTION].update_one(
        {"_id": job_id},
        {"$set": {
            "status": "failed" if error else "completed",
            "finished_at": datetime.now(timezone.utc),
            "result": result,
            "error": error,
        }},
    )
