"""Dedicated ingestion worker.

Run with::

    python -m app.ingestion.worker

It polls the MongoDB job queue, runs ``ingest_tenant`` for each claimed job and
updates the shared ingestion status/metrics. No Celery/ARQ dependency needed.
"""
import asyncio
import logging
import os
import signal

from app.ingestion.jobs import claim_next_job, ensure_job_indexes, finish_job
from app.ingestion.service import ingest_tenant
from app.observability import otel, tracing

logger = logging.getLogger(__name__)


async def _worker_loop(stop: asyncio.Event) -> None:
    poll_seconds = float(os.getenv("INGESTION_WORKER_POLL_SECONDS", "2"))
    while not stop.is_set():
        try:
            job = await claim_next_job()
        except Exception as exc:
            logger.warning("ingestion_worker_claim_failed", error=str(exc))
            await asyncio.sleep(poll_seconds)
            continue

        if job is None:
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
            except asyncio.TimeoutError:
                pass
            continue

        job_id = job["_id"]
        tenant_id = job.get("tenant_id") or "default-tenant"
        full_reindex = bool(job.get("full_reindex"))
        logger.info("ingestion_job_started", job_id=str(job_id), tenant_id=tenant_id,
                    full_reindex=full_reindex)
        try:
            result = await ingest_tenant(tenant_id, full_reindex=full_reindex)
            await finish_job(job_id, result=result)
            logger.info("ingestion_job_completed", job_id=str(job_id), result=result)
        except Exception as exc:
            await finish_job(job_id, error=f"{type(exc).__name__}: {exc}")
            logger.exception("ingestion_job_failed", job_id=str(job_id))


async def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper())
    otel.setup()
    otel.instrument_libraries()
    await ensure_job_indexes()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    logger.info("ingestion_worker_started")
    try:
        await _worker_loop(stop)
    finally:
        tracing.shutdown()
        logger.info("ingestion_worker_stopped")


if __name__ == "__main__":
    asyncio.run(main())
