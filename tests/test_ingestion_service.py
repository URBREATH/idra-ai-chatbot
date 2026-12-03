from contextlib import ExitStack, contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _make_collection():
    collection = MagicMock()
    collection.count.return_value = 0
    return collection


@contextmanager
def _ingestion_env(datasets, *, deleted=None, all_ids=None, collection=None, build_text="Dataset payload"):
    """Patch every external dependency of the ingestion service.

    ``build_payload`` is stubbed so the tests never call Ollama for semantic
    enrichment; the real chunker is still exercised.
    """
    collection = collection or _make_collection()
    with ExitStack() as stack:
        stack.enter_context(
            patch("app.ingestion.service.get_datasets_since", new=AsyncMock(return_value=datasets))
        )
        stack.enter_context(
            patch("app.ingestion.service.get_deleted_dataset_ids", new=AsyncMock(return_value=deleted or []))
        )
        stack.enter_context(
            patch("app.ingestion.service.get_all_dataset_ids", new=AsyncMock(return_value=all_ids or []))
        )
        mock_get_collection = stack.enter_context(
            patch("app.ingestion.service.get_tenant_collection", return_value=collection)
        )
        stack.enter_context(
            patch("app.ingestion.service.reset_tenant_collection", return_value=collection)
        )
        mock_delete = stack.enter_context(
            patch("app.ingestion.service.delete_documents_from_collection")
        )
        stack.enter_context(
            patch("app.ingestion.service.build_payload", new=AsyncMock(return_value=build_text))
        )
        stack.enter_context(
            patch(
                "app.ingestion.service.generate_batch_embeddings",
                new=AsyncMock(side_effect=lambda texts: [[0.1] * 1024 for _ in texts]),
            )
        )
        yield collection, mock_delete, mock_get_collection


@pytest.mark.asyncio
async def test_ingest_tenant_processes_datasets():
    datasets = [
        {"_id": {"id": "ds1", "type": "Dataset"}, "title": "Dataset 1", "publisher": "BEOPEN"},
        {"_id": {"id": "ds2", "type": "Dataset"}, "description": "Description 2"},
    ]

    with _ingestion_env(datasets) as (collection, _, _):
        from app.ingestion.service import ingest_tenant

        result = await ingest_tenant("tenant_abc")

    assert result["processed"] >= 1
    assert result["total_datasets"] == 2
    collection.upsert.assert_called_once()


@pytest.mark.asyncio
async def test_ingest_tenant_upserts_non_empty_documents():
    datasets = [
        {"_id": {"id": "ds1", "type": "Dataset"}},
        {"_id": {"id": "ds2", "type": "Dataset"}, "title": "Valid Dataset"},
    ]

    with _ingestion_env(datasets) as (collection, _, _):
        from app.ingestion.service import ingest_tenant

        await ingest_tenant("tenant_abc")

    kwargs = collection.upsert.call_args.kwargs
    assert kwargs["ids"]
    assert all(kwargs["documents"])
    assert all(kwargs["metadatas"])


@pytest.mark.asyncio
async def test_ingest_tenant_uses_dataset_id_in_chunk_ids():
    datasets = [
        {"_id": {"id": "urn:ngsi-ld:Dataset:123", "type": "Dataset"}, "title": "Test Dataset"}
    ]

    with _ingestion_env(datasets) as (collection, _, _):
        from app.ingestion.service import ingest_tenant

        await ingest_tenant("tenant_xyz")

    ids = collection.upsert.call_args.kwargs["ids"]
    assert any("urn:ngsi-ld:Dataset:123" in chunk_id for chunk_id in ids)


@pytest.mark.asyncio
async def test_ingest_tenant_creates_correct_collection_name():
    datasets = [{"_id": {"id": "ds1"}, "title": "Test"}]

    with _ingestion_env(datasets) as (_, _, mock_get_collection):
        from app.ingestion.service import ingest_tenant

        await ingest_tenant("my_tenant")

    mock_get_collection.assert_called_once_with("my_tenant")


@pytest.mark.asyncio
async def test_ingest_tenant_full_reindex_deletes_existing():
    with _ingestion_env([], all_ids=["ds1", "ds2"]) as (_, mock_delete, _):
        from app.ingestion.service import ingest_tenant

        result = await ingest_tenant("tenant_abc", full_reindex=True)

    mock_delete.assert_called_once()
    assert set(mock_delete.call_args.args[1]) == {"ds1", "ds2"}
    assert result["total_datasets"] == 0


@pytest.mark.asyncio
async def test_ingest_tenant_returns_result():
    datasets = [{"_id": {"id": "ds1"}, "title": "Dataset 1"}]

    with _ingestion_env(datasets) as (_, _, _):
        from app.ingestion.service import ingest_tenant

        result = await ingest_tenant("tenant_abc")

    assert isinstance(result, dict)
    for key in ("processed", "deleted", "total_datasets", "unchanged", "errors"):
        assert key in result


@pytest.mark.asyncio
async def test_ingest_tenant_deletes_incremental_deletes():
    """Datasets removed from the source must also be removed from ChromaDB."""
    deleted_ids = ["ds-removed-1", "ds-removed-2"]

    with _ingestion_env([], deleted=deleted_ids) as (collection, mock_delete, _):
        from app.ingestion.service import ingest_tenant

        await ingest_tenant("tenant_abc")

    mock_delete.assert_called_once_with(collection, deleted_ids)
