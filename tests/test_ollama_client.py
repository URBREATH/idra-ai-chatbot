from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.fixture
def mock_http():
    """Patch the shared HTTP client used by every LLM call."""
    fake = AsyncMock()
    with patch("app.ollama.client.get_http_client", return_value=fake):
        yield fake


def _response(payload, *, status_error=None):
    response = MagicMock()
    response.json.return_value = payload
    if status_error is not None:
        response.raise_for_status.side_effect = status_error
    else:
        response.raise_for_status = MagicMock()
    return response


@pytest.mark.asyncio
async def test_generate_embedding_returns_vector(mock_http):
    mock_http.post.return_value = _response({"embeddings": [[0.1, 0.2, 0.3]]})

    from app.ollama.client import generate_embedding

    result = await generate_embedding("test text")

    assert result == [0.1, 0.2, 0.3]
    assert mock_http.post.call_args[0][0].endswith("/api/embed")


@pytest.mark.asyncio
async def test_generate_embedding_uses_custom_model(mock_http):
    mock_http.post.return_value = _response({"embeddings": [[0.5] * 1024]})

    from app.ollama.client import generate_embedding

    await generate_embedding("test", model="custom-model")

    call_args = mock_http.post.call_args
    assert call_args[1]["json"]["model"] == "custom-model"
    assert call_args[1]["json"]["truncate"] is True


@pytest.mark.asyncio
async def test_generate_embedding_raises_on_error(mock_http):
    mock_http.post.return_value = _response({}, status_error=Exception("API Error"))

    from app.ollama.client import generate_embedding

    with pytest.raises(Exception):
        await generate_embedding("test")


@pytest.mark.asyncio
async def test_generate_completion_returns_text(mock_http):
    mock_http.post.return_value = _response({"message": {"content": "Generated response"}})

    from app.ollama.client import generate_completion

    result = await generate_completion("What is this?")

    assert result == "Generated response"


@pytest.mark.asyncio
async def test_generate_completion_uses_default_model(mock_http):
    mock_http.post.return_value = _response({"message": {"content": "response"}})

    from app.ollama.client import generate_completion

    await generate_completion("prompt")

    assert "chat" in mock_http.post.call_args[0][0]


@pytest.mark.asyncio
async def test_generate_completion_sends_system_message_before_user_prompt(mock_http):
    mock_http.post.return_value = _response({"message": {"content": "respuesta"}})

    from app.ollama.client import generate_completion

    await generate_completion("pregunta", system="Responde en español")

    messages = mock_http.post.call_args.kwargs["json"]["messages"]
    assert messages == [
        {"role": "system", "content": "Responde en español"},
        {"role": "user", "content": "pregunta"},
    ]
    assert mock_http.post.call_args.kwargs["json"]["keep_alive"] == -1
    assert mock_http.post.call_args.kwargs["json"]["options"]["num_ctx"] == 16384
    assert mock_http.post.call_args.kwargs["json"]["options"]["num_predict"] == 4096


@pytest.mark.asyncio
async def test_generate_completion_logs_when_response_reaches_token_limit(mock_http, caplog):
    mock_http.post.return_value = _response(
        {"message": {"content": "Partial response"}, "done_reason": "length"}
    )

    from app.ollama.client import generate_completion

    result = await generate_completion("prompt")

    assert result == "Partial response"
    assert "reached the configured token limit" in caplog.text


def _http_error_response(status_code):
    response = MagicMock(status_code=status_code, text=f"error {status_code}", reason_phrase="Error")
    response.json.side_effect = ValueError("not json")
    return response


@pytest.mark.asyncio
async def test_post_with_retry_retries_transient_5xx(monkeypatch):
    import httpx

    from app.ollama import client as ollama_client

    monkeypatch.setattr(ollama_client, "RETRY_BACKOFF", 0.0)
    bad = _http_error_response(503)
    bad.raise_for_status.side_effect = httpx.HTTPStatusError(
        "503", request=httpx.Request("POST", "http://x"), response=bad
    )
    good = MagicMock()
    good.raise_for_status = MagicMock()
    good.json.return_value = {"ok": True}

    http = AsyncMock()
    http.post.side_effect = [bad, good]

    data, attempt = await ollama_client._post_with_retry(http, "http://x", {})

    assert data == {"ok": True}
    assert attempt == 2
    assert http.post.await_count == 2


@pytest.mark.asyncio
async def test_post_with_retry_does_not_retry_client_errors(monkeypatch):
    import httpx

    from app.ollama import client as ollama_client

    monkeypatch.setattr(ollama_client, "RETRY_BACKOFF", 0.0)
    bad = _http_error_response(400)
    bad.raise_for_status.side_effect = httpx.HTTPStatusError(
        "400", request=httpx.Request("POST", "http://x"), response=bad
    )

    http = AsyncMock()
    http.post.return_value = bad

    with pytest.raises(httpx.HTTPStatusError):
        await ollama_client._post_with_retry(http, "http://x", {})

    assert http.post.await_count == 1


@pytest.mark.asyncio
async def test_post_with_retry_retries_transport_errors(monkeypatch):
    import httpx

    from app.ollama import client as ollama_client

    monkeypatch.setattr(ollama_client, "RETRY_BACKOFF", 0.0)
    good = MagicMock()
    good.raise_for_status = MagicMock()
    good.json.return_value = {"ok": True}

    http = AsyncMock()
    http.post.side_effect = [
        httpx.ConnectError("down", request=httpx.Request("POST", "http://x")),
        good,
    ]

    data, attempt = await ollama_client._post_with_retry(http, "http://x", {})

    assert data == {"ok": True}
    assert attempt == 2


def test_shared_http_client_is_reused(monkeypatch):
    from app.ollama import client as ollama_client

    created = []

    class FakeClient:
        def __init__(self, **kwargs):
            created.append(kwargs)

        async def aclose(self):
            pass

    monkeypatch.setattr(ollama_client.httpx, "AsyncClient", FakeClient)
    ollama_client.reset_http_client_for_tests()
    try:
        first = ollama_client.get_http_client()
        second = ollama_client.get_http_client()
    finally:
        ollama_client.reset_http_client_for_tests()

    assert first is second
    assert len(created) == 1
    assert "limits" in created[0]
