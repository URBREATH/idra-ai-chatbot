from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.ingestion import jobs


def _db_with_collection(collection):
    db = MagicMock()
    db.__getitem__.return_value = collection
    return db


@pytest.mark.asyncio
async def test_enqueue_returns_none_when_active_job_exists():
    collection = MagicMock()
    collection.find_one = AsyncMock(return_value={"_id": "active"})
    db = _db_with_collection(collection)

    with patch.object(jobs, "get_database", return_value=db):
        result = await jobs.enqueue_ingestion_job("tenant")

    assert result is None
    collection.insert_one.assert_not_called()


@pytest.mark.asyncio
async def test_enqueue_inserts_queued_job():
    collection = MagicMock()
    collection.find_one = AsyncMock(return_value=None)
    collection.insert_one = AsyncMock(return_value=MagicMock(inserted_id="job-1"))
    db = _db_with_collection(collection)

    with patch.object(jobs, "get_database", return_value=db):
        result = await jobs.enqueue_ingestion_job("tenant", full_reindex=True)

    assert result == "job-1"
    doc = collection.insert_one.await_args.args[0]
    assert doc["status"] == "queued"
    assert doc["tenant_id"] == "tenant"
    assert doc["full_reindex"] is True


@pytest.mark.asyncio
async def test_claim_next_job_marks_it_running():
    collection = MagicMock()
    collection.find_one_and_update = AsyncMock(
        return_value={"_id": "job-1", "status": "running"}
    )
    db = _db_with_collection(collection)

    with patch.object(jobs, "get_database", return_value=db):
        job = await jobs.claim_next_job()

    assert job["_id"] == "job-1"
    args, kwargs = collection.find_one_and_update.call_args
    assert args[0] == {"status": "queued"}
    assert kwargs["sort"] == [("created_at", 1)]


@pytest.mark.asyncio
async def test_finish_job_marks_completed_or_failed():
    collection = MagicMock()
    collection.update_one = AsyncMock()
    db = _db_with_collection(collection)

    with patch.object(jobs, "get_database", return_value=db):
        await jobs.finish_job("job-1", result={"processed": 1})
        await jobs.finish_job("job-2", error="boom")

    first = collection.update_one.await_args_list[0].args[1]["$set"]
    second = collection.update_one.await_args_list[1].args[1]["$set"]
    assert first["status"] == "completed"
    assert first["result"] == {"processed": 1}
    assert second["status"] == "failed"
    assert second["error"] == "boom"
