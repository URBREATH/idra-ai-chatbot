import asyncio

import pytest
from unittest.mock import patch, AsyncMock, MagicMock
from fastapi import HTTPException


def test_build_prompt_injects_context_and_enforces_no_hallucination():
    from app.chat.services.chat_service import build_prompt

    system, prompt = build_prompt("Show datasets about air quality", "NO2 anomalies detected in Rome. PM10 levels critical.")

    assert "Show datasets about air quality" in prompt
    assert "NO2 anomalies detected in Rome" in prompt
    assert "PM10 levels critical" in prompt
    assert "context" in system.lower()


def test_build_prompt_empty_context_uses_placeholder():
    from app.chat.services.chat_service import build_prompt

    _, prompt = build_prompt("Show datasets about air quality", "")
    assert "Show datasets about air quality" in prompt
    assert "(no context available)" in prompt


def test_build_prompt_includes_previous_conversation_when_available():
    from app.chat.services.chat_service import build_prompt

    _, prompt = build_prompt(
        "And in Milan?",
        "Dataset: Air quality by city",
        "User: Show air quality in Rome\nAssistant: Here are the results",
    )

    assert "Previous conversation:" in prompt
    assert "User: Show air quality in Rome" in prompt
    assert "Question: And in Milan?" in prompt


@pytest.mark.parametrize("message", [
    "Città, mobilità & qualità dell’aria — (2024) {JSON}",
    'Virgolette: "doppie" e \'singole\'',
    "Prima riga\nSeconda riga\t😀",
    "Simboli: [] {} <> / \\ | @ # €",
])
def test_build_prompt_preserves_unicode_and_special_characters(message):
    from app.chat.services.chat_service import build_prompt

    _, prompt = build_prompt(message, "context")
    assert message in prompt


def test_chat_request_normalizes_decomposed_unicode():
    from app.chat.dto.models import ChatRequest

    request = ChatRequest(message="Citta\u0300 e mobilita\u0300")
    assert request.message == "Città e mobilità"


@pytest.mark.parametrize(("message", "language_code"), [
    ("Datos de movilidad", "es"),
    ("Mostrami i dati sul traffico", "it"),
    ("Montrez-moi les données de trafic", "fr"),
    ("Zeig mir Verkehrsdaten", "de"),
])
def test_local_language_detector_handles_clear_queries(message, language_code):
    from app.chat.services.chat_service import _detect_language_locally

    detected_code, _, _ = _detect_language_locally(message)
    assert detected_code == language_code


@pytest.mark.asyncio
async def test_detect_language_uses_llm_for_ambiguous_local_result():
    from app.chat.services.chat_service import _detect_language

    with patch(
        "app.chat.services.chat_service._detect_language_locally",
        return_value=(None, 0.45, 0.01),
    ):
        with patch(
            "app.ollama.client.generate_completion",
            new=AsyncMock(return_value="es"),
        ) as mock_llm:
            assert await _detect_language("Dame datos de tráfico") == "es"

    detector_prompt = mock_llm.await_args.args[0]
    assert "Dame datos de tráfico" in detector_prompt
    assert "ISO 639-1" in detector_prompt


@pytest.mark.asyncio
async def test_detect_language_does_not_call_llm_for_reliable_local_result():
    from app.chat.services.chat_service import _detect_language

    with patch(
        "app.chat.services.chat_service._detect_language_locally",
        return_value=("es", 0.85, 0.70),
    ):
        with patch("app.ollama.client.generate_completion", new=AsyncMock()) as mock_llm:
            assert await _detect_language("Datos sobre movilidad") == "es"

    mock_llm.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["😀", "{} []", "!!!", "@#$%"])
async def test_symbol_only_input_does_not_call_language_llm(message):
    from app.chat.services.chat_service import _detect_language

    with patch("app.ollama.client.generate_completion", new=AsyncMock()) as mock_llm:
        assert await _detect_language(message) is None

    mock_llm.assert_not_awaited()


@pytest.mark.asyncio
async def test_ambiguous_language_llm_has_short_timeout():
    from app.chat.services.chat_service import _detect_language

    async def slow_completion(*args, **kwargs):
        await asyncio.sleep(1)

    with patch(
        "app.chat.services.chat_service._detect_language_locally",
        return_value=(None, 0.30, 0.01),
    ):
        with patch("app.chat.services.chat_service.LANGUAGE_DETECTION_TIMEOUT", 0.01):
            with patch("app.ollama.client.generate_completion", side_effect=slow_completion):
                assert await _detect_language("é") is None


@pytest.mark.asyncio
async def test_detect_language_rejects_non_iso_llm_response():
    from app.chat.services.chat_service import _detect_language

    with patch(
        "app.chat.services.chat_service._detect_language_locally",
        return_value=(None, 0.40, 0.02),
    ):
        with patch(
            "app.ollama.client.generate_completion",
            new=AsyncMock(return_value="The language is Spanish."),
        ):
            assert await _detect_language("Dame datos") is None


def test_spanish_prompt_overrides_english_context_language():
    from app.chat.services.chat_service import build_prompt

    system, prompt = build_prompt(
        "Dame datos de tráfico",
        "Title: Road traffic data\nDescription: Traffic counts in European cities",
        lang_code="es",
    )

    assert 'ISO 639-1 code "es"' in system
    assert "exclusively in that language" in system
    assert "Dame datos de tráfico" in prompt


@pytest.mark.asyncio
async def test_generate_answer_returns_response_with_sources_and_conversation_id():
    mock_collection = MagicMock()
    mock_collection.query.return_value = {
        "ids": [["doc1", "doc2"]],
        "distances": [[0.1, 0.2]],
        "metadatas": [[
            {"tenant_id": "tenant_a", "dataset_id": "ds1", "title": "NO2 Air Quality", "publisher": "BEOPEN", "url": "https://a.com"},
            {"tenant_id": "tenant_a", "dataset_id": "ds2", "title": "PM10 Air Quality", "publisher": "EEA", "url": "https://b.com"},
        ]],
        "documents": [["no2 anomalies in rome", "pm10 levels critical"]],
    }

    with patch("app.chroma.client.get_tenant_collection", return_value=mock_collection):
        with patch("app.ollama.client.generate_embedding", new=AsyncMock(return_value=[0.1] * 1024)):
            with patch("app.chat.services.chat_service.rerank", return_value=[0, 1]):
                with patch("app.ollama.client.generate_completion", new=AsyncMock(return_value="Based on the datasets, air quality shows anomalies.")):
                    from app.chat.services.chat_service import generate_answer

                    response = await generate_answer(
                        message="Show datasets about air quality",
                        conversation_id=None,
                        tenant_id="tenant_a",
                    )

    assert response.answer.startswith("Based on the datasets, air quality shows anomalies.")
    assert response.conversationId is not None
    assert len(response.sources) == 2
    assert response.sources[0].title == "NO2 Air Quality"
    assert response.sources[0].datasetId == "ds1"
    assert response.sources[1].datasetId == "ds2"


@pytest.mark.asyncio
async def test_generate_answer_no_result_workflow_uses_spanish_prompt():
    mock_collection = MagicMock()
    mock_collection.query.return_value = {"ids": [[]], "distances": [[]], "metadatas": [[]], "documents": [[]]}

    with patch("app.chroma.client.get_tenant_collection", return_value=mock_collection):
        with patch("app.ollama.client.generate_embedding", new=AsyncMock(return_value=[0.1] * 1024)) as mock_embed:
            with patch("app.ollama.client.generate_completion", new=AsyncMock(return_value="No encontré recursos.")) as mock_llm:
                from app.chat.services.chat_service import generate_answer

                response = await generate_answer(
                    message="Dame datos sobre un tema desconocido",
                    conversation_id=None,
                    tenant_id="tenant_a",
                )

    assert response.answer == "No encontré recursos."
    assert response.sources == []
    assert response.conversationId is not None
    mock_embed.assert_awaited_once()
    assert mock_llm.await_count == 1
    no_result_call = mock_llm.await_args_list[0]
    assert 'ISO 639-1 code "es"' in no_result_call.kwargs["system"]


@pytest.mark.asyncio
async def test_generate_answer_does_not_leak_instructions_when_no_result_llm_fails():
    with patch("app.chat.services.chat_service.embed_query", new=AsyncMock(return_value=[])):
        with patch("app.ollama.client.generate_completion", new=AsyncMock(side_effect=RuntimeError("offline"))):
            from app.chat.services.chat_service import generate_answer, get_no_alternative_message

            response = await generate_answer(
                message="¿Qué datos hay sobre tráfico?",
                conversation_id=None,
                tenant_id="tenant_a",
            )

    assert response.answer == get_no_alternative_message("es")
    assert "You are an assistant" not in response.answer


@pytest.mark.asyncio
async def test_generate_answer_no_alternative_translated_in_italian():
    with patch("app.chat.services.chat_service.embed_query", new=AsyncMock(return_value=[])):
        with patch("app.ollama.client.generate_completion", new=AsyncMock(side_effect=RuntimeError("offline"))):
            from app.chat.services.chat_service import generate_answer, get_no_alternative_message

            response = await generate_answer(
                message="Quali dati ci sono sul traffico a Bologna?",
                conversation_id=None,
                tenant_id="tenant_a",
            )

    assert response.answer == get_no_alternative_message("it")


@pytest.mark.asyncio
async def test_generate_answer_preserves_existing_conversation_id():
    mock_collection = MagicMock()
    mock_collection.query.return_value = {"ids": [[]], "distances": [[]], "metadatas": [[]], "documents": [[]]}

    with patch("app.chroma.client.get_tenant_collection", return_value=mock_collection):
        with patch("app.ollama.client.generate_embedding", new=AsyncMock(return_value=[0.1] * 1024)):
            with patch("app.ollama.client.generate_completion", new=AsyncMock(side_effect=["en", "10", "answer"])):
                from app.chat.services.chat_service import generate_answer

                response = await generate_answer(
                    message="anything",
                    conversation_id="existing-uuid-123",
                    tenant_id="tenant_a",
                )

    assert response.conversationId == "existing-uuid-123"


@pytest.mark.asyncio
async def test_generate_answer_uses_temperature_zero_for_determinism():
    mock_collection = MagicMock()
    mock_collection.query.return_value = {
        "ids": [["doc1"]],
        "distances": [[0.1]],
        "metadatas": [[{"tenant_id": "tenant_a", "dataset_id": "ds1", "title": "T"}]],
        "documents": [["some text"]],
    }

    with patch("app.chroma.client.get_tenant_collection", return_value=mock_collection):
        with patch("app.ollama.client.generate_embedding", new=AsyncMock(return_value=[0.1] * 1024)):
            with patch("app.ollama.client.generate_completion", new=AsyncMock(return_value="answer")) as mock_llm:
                from app.chat.services.chat_service import generate_answer

                await generate_answer(message="q", conversation_id=None, tenant_id="tenant_a")

    call_kwargs = mock_llm.call_args.kwargs
    assert call_kwargs.get("temperature") == 0.0


@pytest.mark.asyncio
async def test_generate_answer_injects_conversation_context_in_prompt():
    with patch("app.chat.services.chat_service.conversation_services.get_context_for_llm", new=AsyncMock(return_value="User: hello\nAssistant: hi")), \
         patch("app.chat.services.chat_service.conversation_services.append_user_message", new=AsyncMock()), \
         patch("app.chat.services.chat_service.conversation_services.append_assistant_message", new=AsyncMock()), \
         patch("app.chat.services.chat_service.conversation_services.get_last_sources", new=AsyncMock(return_value=[])), \
         patch("app.chat.services.chat_service.embed_query", new=AsyncMock(return_value=[0.2] * 4)), \
         patch("app.chat.services.chat_service.vector_search", return_value={
             "documents": [["dataset chunk"]],
             "metadatas": [[{"dataset_id": "ds1", "title": "Dataset 1", "publisher": "EU", "url": "https://example.org"}]],
             "distances": [[0.1]],
         }), \
         patch("app.chat.services.chat_service.rerank", return_value=[0]), \
         patch("app.chat.services.chat_service.assemble_context", return_value=("Dataset 1 context", [])), \
         patch("app.ollama.client.generate_completion", new=AsyncMock(return_value="ok")) as mock_llm:
        from app.chat.services.chat_service import generate_answer

        await generate_answer(
            message="next question",
            conversation_id="conv-1",
            tenant_id="tenant-a",
            user_id="user-1",
        )

    prompt_arg = mock_llm.await_args.args[0]
    assert "Previous conversation:" in prompt_arg
    assert "User: hello" in prompt_arg


@pytest.mark.asyncio
async def test_generate_answer_raises_400_for_unknown_model():
    with patch("app.ollama.client.list_models", new=AsyncMock(return_value=["llama3", "mistral"])):
        from app.chat.services.chat_service import generate_answer

        with pytest.raises(HTTPException) as exc:
            await generate_answer(
                message="hello",
                conversation_id="conv-1",
                tenant_id="tenant-a",
                model="unknown-model",
            )

    assert exc.value.status_code == 400
    assert "not found" in str(exc.value.detail)


def test_build_prompt_instructs_translating_foreign_titles():
    from app.chat.services.chat_service import build_prompt

    system, prompt = build_prompt(
        "Mostrami i dataset sulla popolazione anziana",
        "Title: Bevolkingsverandering\nLink: https://example.org/ds1",
        lang_code="it",
    )

    assert "translating dataset titles" in system.lower()
    assert "translate" in prompt.lower() or "translating" in prompt.lower()
    assert "copy every title" not in prompt.lower()


@pytest.mark.asyncio
async def test_generate_answer_syncs_translated_titles_to_sources():
    mock_collection = MagicMock()
    mock_collection.query.return_value = {
        "ids": [["doc1", "doc2"]],
        "distances": [[0.1, 0.2]],
        "metadatas": [[
            {
                "tenant_id": "tenant_a",
                "dataset_id": "ds1",
                "title": "Bevolkingsverandering",
                "url": "https://ec.europa.eu/eurostat/demo_r_gind3",
            },
            {
                "tenant_id": "tenant_a",
                "dataset_id": "ds2",
                "title": "Πληθυσμός την 1η Ιανουαρίου",
                "url": "https://ec.europa.eu/eurostat/demo_r_pjanaggr3",
            },
        ]],
        "documents": [["demographic change", "population by age"]],
    }
    translated_answer = (
        "Ho trovato due risorse.\n\n"
        "1. **Cambiamento demografico**\n"
        "   Descrive i tassi demografici.\n"
        "   Link: https://ec.europa.eu/eurostat/demo_r_gind3\n\n"
        "2. Popolazione al 1° gennaio\n"
        "   Descrive la popolazione per età.\n"
        "   Link: https://ec.europa.eu/eurostat/demo_r_pjanaggr3"
    )

    with patch("app.chroma.client.get_tenant_collection", return_value=mock_collection):
        with patch("app.ollama.client.generate_embedding", new=AsyncMock(return_value=[0.1] * 1024)):
            with patch("app.chat.services.chat_service.rerank", return_value=[0, 1]):
                with patch("app.ollama.client.generate_completion", new=AsyncMock(return_value=translated_answer)):
                    from app.chat.services.chat_service import generate_answer

                    response = await generate_answer(
                        message="Mostrami i dati sulla popolazione anziana",
                        conversation_id=None,
                        tenant_id="tenant_a",
                    )

    assert response.sources[0].title == "Cambiamento demografico"
    assert response.sources[1].title == "Popolazione al 1° gennaio"


def test_localized_fallback_headers():
    from app.chat.services.chat_service import get_closest_header, get_no_match_notice

    assert "Non ho trovato" in get_closest_header("it")
    assert "Non ho trovato" in get_no_match_notice("it")
    assert "I couldn't match" in get_closest_header(None)


def test_invented_links_returns_only_urls_absent_from_allowed_text():
    from app.chat.services.chat_service import invented_links

    allowed = "Source: https://example.org/ds1"
    answer = "See https://example.org/ds1 and https://invented.example/evil."

    assert invented_links(answer, allowed) == ["https://invented.example/evil"]


def test_ensure_links_adds_missing_link_for_a_cited_title():
    from app.chat.services.chat_service import ensure_links

    answer = "1. Air quality dataset\n   Useful data."
    resources = [{"title": "Air quality dataset", "url": "https://example.org/ds1"}]

    result = ensure_links(answer, resources)

    assert "https://example.org/ds1" in result


def test_ensure_links_keeps_answer_when_no_resource_is_cited_and_no_fallback():
    from app.chat.services.chat_service import ensure_links

    answer = "General advice with no catalog resources."
    resources = [{"title": "Air quality dataset", "url": "https://example.org/ds1"}]

    assert ensure_links(answer, resources) == answer


def test_list_resources_deduplicates_and_always_includes_links():
    from app.chat.services.chat_service import list_resources

    resources = [
        {"title": "Dataset A", "url": "https://example.org/a"},
        {"title": "Dataset A", "url": "https://example.org/a"},
        {"title": "Dataset B", "url": "https://example.org/b"},
    ]

    result = list_resources(resources)

    assert result.count("Dataset A") == 1
    assert result.count("Dataset B") == 1
    assert "https://example.org/a" in result
    assert "https://example.org/b" in result


def test_filter_by_format_returns_only_matching_resources():
    from app.chat.services.chat_service import filter_by_format

    resources = [
        {"title": "CSV dataset", "url": "https://example.org/a", "format": ["CSV"]},
        {"title": "JSON dataset", "url": "https://example.org/b", "format": ["JSON"]},
    ]

    result = filter_by_format(resources, "CSV")

    assert "CSV dataset" in result
    assert "JSON dataset" not in result


def test_filter_by_format_reports_when_previous_resources_have_no_format_info():
    from app.chat.services.chat_service import filter_by_format

    result = filter_by_format([{"title": "No format", "url": "https://example.org/a"}], "CSV")

    assert "don't include format information" in result
