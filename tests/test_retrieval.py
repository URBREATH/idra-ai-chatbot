from unittest.mock import MagicMock, patch

from app.retrieval.reranker.reranker import _distance_based_rank
from app.retrieval.vector_search.searcher import (
    search_for_message,
    vector_search,
    wants_file,
)


def test_wants_file_detects_format_keywords():
    assert wants_file("I need to download the CSV file") is True
    assert wants_file("show datasets about air quality") is False


def test_vector_search_combines_tenant_and_entity_type_filters():
    collection = MagicMock()
    collection.query.return_value = {"ids": [[]], "distances": [[]], "metadatas": [[]], "documents": [[]]}

    with patch("app.chroma.client.get_tenant_collection", return_value=collection):
        vector_search("tenant_a", [0.1] * 4)

    kwargs = collection.query.call_args.kwargs
    assert kwargs["query_embeddings"] == [[0.1] * 4]
    assert kwargs["n_results"] == 10
    assert {"tenant_id": "tenant_a"} in kwargs["where"]["$and"]
    assert {"entity_type": "Dataset"} in kwargs["where"]["$and"]


def test_vector_search_keeps_extra_metadata_filters():
    collection = MagicMock()
    collection.query.return_value = {"ids": [[]], "distances": [[]], "metadatas": [[]], "documents": [[]]}

    with patch("app.chroma.client.get_tenant_collection", return_value=collection):
        vector_search("tenant_a", [0.1] * 4, n_results=5, where={"theme": "air_quality"})

    kwargs = collection.query.call_args.kwargs
    assert kwargs["n_results"] == 5
    assert {"theme": "air_quality"} in kwargs["where"]["$and"]
    assert {"entity_type": "Dataset"} in kwargs["where"]["$and"]


def test_search_for_message_targets_distributions_for_file_requests():
    with patch("app.retrieval.vector_search.searcher.vector_search", return_value={}) as search:
        search_for_message("tenant_a", "download the CSV", [0.1], wanted_format="CSV")

    kwargs = search.call_args.kwargs
    assert kwargs["where"] == {
        "entity_type": "DistributionDCAT-AP",
        "format": {"$contains": "CSV"},
    }


def test_search_for_message_defaults_to_datasets():
    with patch("app.retrieval.vector_search.searcher.vector_search", return_value={}) as search:
        search_for_message("tenant_a", "datasets about air quality", [0.1])

    assert search.call_args.kwargs["where"] is None


def test_distance_based_rank_orders_ascending_and_truncates():
    distances = [0.9, 0.1, 0.5, 0.3]

    assert _distance_based_rank(distances, top_k=2) == [1, 3]
    assert _distance_based_rank(distances) == [1, 3, 2, 0]
    assert _distance_based_rank([], top_k=3) == []
