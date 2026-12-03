from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app import main
from app.ingestion import service as ingestion_service


@pytest.mark.asyncio
async def test_ingestion_status_persists_to_mongo(monkeypatch):
    monkeypatch.setattr(ingestion_service, "INGESTION_STATUS_BACKEND", "mongo")
    collection = MagicMock()
    collection.update_one = AsyncMock()
    db = MagicMock()
    db.__getitem__.return_value = collection

    with patch.object(ingestion_service, "get_database", return_value=db):
        await ingestion_service._persist_status()

    collection.update_one.assert_awaited_once()
    args, kwargs = collection.update_one.call_args
    assert args[0] == {"_id": "global"}
    assert kwargs["upsert"] is True
    assert "$set" in args[1]


@pytest.mark.asyncio
async def test_ingestion_status_loads_from_mongo(monkeypatch):
    monkeypatch.setattr(ingestion_service, "INGESTION_STATUS_BACKEND", "mongo")
    now = datetime.now(timezone.utc)
    collection = MagicMock()
    collection.find_one = AsyncMock(return_value={
        "_id": "global",
        "running": True,
        "processed": 10,
        "remaining": 2,
        "last_ingestion": now,
        "start_time": now,
        "sources": ["mysql"],
        "last_result": {"processed": 10},
        "last_error": None,
    })
    db = MagicMock()
    db.__getitem__.return_value = collection

    with patch.object(ingestion_service, "get_database", return_value=db):
        status = await ingestion_service.get_ingestion_status()

    assert status.running is True
    assert status.processed == 10
    assert status.remaining == 2
    assert status.sources == ["mysql"]
    assert status.last_ingestion == now


@pytest.mark.asyncio
async def test_metrics_persist_and_merge_from_mongo(monkeypatch):
    monkeypatch.setattr(main, "METRICS_BACKEND", "mongo")
    collection = MagicMock()
    collection.update_one = AsyncMock()
    cursor = MagicMock()
    cursor.to_list = AsyncMock(return_value=[{"_id": "feedback_positive", "value": 5}])
    collection.find.return_value = cursor
    db = MagicMock()
    db.__getitem__.return_value = collection

    with patch.object(main, "get_database", return_value=db):
        await main._inc_metric("feedback_positive", 2)
        counters = await main._get_metrics()

    collection.update_one.assert_awaited_once()
    assert counters["feedback_positive"] == 5


@pytest.mark.asyncio
async def test_metrics_memory_backend_does_not_touch_mongo(monkeypatch):
    monkeypatch.setattr(main, "METRICS_BACKEND", "memory")
    with patch.object(main, "get_database") as get_db:
        await main._inc_metric("ingestion_runs")
        counters = await main._get_metrics()

    get_db.assert_not_called()
    assert counters["ingestion_runs"] >= 1
