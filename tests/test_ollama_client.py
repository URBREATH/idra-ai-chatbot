import pytest
from unittest.mock import patch, MagicMock, AsyncMock

@pytest.mark.asyncio
async def test_generate_embedding_returns_vector():
    mock_response = MagicMock()
    mock_response.json.return_value = {"embeddings": [[0.1, 0.2, 0.3]]}
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.AsyncClient") as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_client

        from app.ollama.client import generate_embedding
        result = await generate_embedding("test text")

        assert result == [0.1, 0.2, 0.3]
        assert mock_client.post.call_args[0][0].endswith("/api/embed")

@pytest.mark.asyncio
async def test_generate_embedding_uses_custom_model():
    mock_response = MagicMock()
    mock_response.json.return_value = {"embeddings": [[0.5] * 1024]}
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.AsyncClient") as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_client

        from app.ollama.client import generate_embedding
        await generate_embedding("test", model="custom-model")

        call_args = mock_client.post.call_args
        assert call_args[1]["json"]["model"] == "custom-model"
        assert call_args[1]["json"]["truncate"] is True

@pytest.mark.asyncio
async def test_generate_embedding_raises_on_error():
    mock_response = MagicMock()
    mock_response.raise_for_status.side_effect = Exception("API Error")
    
    with patch("httpx.AsyncClient") as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_client
        
        from app.ollama.client import generate_embedding
        with pytest.raises(Exception):
            await generate_embedding("test")

@pytest.mark.asyncio
async def test_generate_completion_returns_text():
    mock_response = MagicMock()
    mock_response.json.return_value = {"message": {"content": "Generated response"}}
    mock_response.raise_for_status = MagicMock()
    
    with patch("httpx.AsyncClient") as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_client
        
        from app.ollama.client import generate_completion
        result = await generate_completion("What is this?")
        
        assert result == "Generated response"

@pytest.mark.asyncio
async def test_generate_completion_uses_default_model():
    mock_response = MagicMock()
    mock_response.json.return_value = {"message": {"content": "response"}}
    mock_response.raise_for_status = MagicMock()
    
    with patch("httpx.AsyncClient") as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_client
        
        from app.ollama.client import generate_completion
        await generate_completion("prompt")
        
        call_args = mock_client.post.call_args
        assert "chat" in call_args[0][0]


@pytest.mark.asyncio
async def test_generate_completion_sends_system_message_before_user_prompt():
    mock_response = MagicMock()
    mock_response.json.return_value = {"message": {"content": "respuesta"}}
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.AsyncClient") as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_client

        from app.ollama.client import generate_completion
        await generate_completion("pregunta", system="Responde en español")

        messages = mock_client.post.call_args.kwargs["json"]["messages"]
        assert messages == [
            {"role": "system", "content": "Responde en español"},
            {"role": "user", "content": "pregunta"},
        ]
        assert mock_client.post.call_args.kwargs["json"]["keep_alive"] == -1
        assert mock_client.post.call_args.kwargs["json"]["options"]["num_ctx"] == 16384
        assert mock_client.post.call_args.kwargs["json"]["options"]["num_predict"] == 4096


@pytest.mark.asyncio
async def test_generate_completion_logs_when_response_reaches_token_limit(caplog):
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "message": {"content": "Partial response"},
        "done_reason": "length",
    }
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.AsyncClient") as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_client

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
