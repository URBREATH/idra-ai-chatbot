import pytest
from pydantic import ValidationError

from app.chat.dto.models import ChatRequest, ChatResponse, SourceReference


def test_chat_request_valid():
    request = ChatRequest(message="Show datasets about air quality", conversationId="uuid-123")
    assert request.message == "Show datasets about air quality"
    assert request.conversationId == "uuid-123"
    assert request.userId is None
    assert request.model is None


def test_chat_request_without_conversation_id():
    request = ChatRequest(message="Test query")
    assert request.message == "Test query"
    assert request.conversationId is None


def test_chat_request_rejects_empty_message():
    with pytest.raises(ValidationError):
        ChatRequest(message="")


def test_chat_request_rejects_message_over_max_length():
    with pytest.raises(ValidationError):
        ChatRequest(message="x" * 5001)


def test_chat_request_normalizes_decomposed_unicode():
    request = ChatRequest(message="Citta\u0300 e mobilita\u0300")
    assert request.message == "Città e mobilità"


def test_chat_response_model():
    response = ChatResponse(
        answer="Several datasets are available.",
        sources=[
            SourceReference(title="NO2 air quality", datasetId="urn:dataset:123", publisher="BEOPEN", url="https://example.com")
        ],
        conversationId="uuid-123",
    )
    assert response.answer == "Several datasets are available."
    assert len(response.sources) == 1
    assert response.conversationId == "uuid-123"
    assert response.traceId is None


def test_source_reference_optional_fields():
    source = SourceReference(title="Dataset", datasetId="id-1")
    assert source.publisher is None
    assert source.url is None
