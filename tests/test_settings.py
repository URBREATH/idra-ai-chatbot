import importlib
import os
from unittest.mock import patch

import pytest


@pytest.fixture
def main_module():
    import app.main as module

    yield module
    # Reload with the real environment so one test cannot leak settings into
    # the next one (app.main builds its FastAPI app at import time).
    importlib.reload(module)


def test_settings_loads_from_env(main_module):
    with patch.dict(
        os.environ,
        {
            "PORT": "8080",
            "MONGODB_URI": "mongodb://custom:27017/test",
            "CHROMA_HOST": "chroma.custom.com",
            "JWT_SECRET": "test-secret",
        },
        clear=True,
    ):
        importlib.reload(main_module)

        assert main_module.settings.port == 8080
        assert main_module.settings.mongo_uri == "mongodb://custom:27017/test"
        assert main_module.settings.chroma_host == "chroma.custom.com"
        assert main_module.settings.jwt_secret == "test-secret"


def test_settings_defaults(main_module):
    with patch.dict(os.environ, {}, clear=True):
        importlib.reload(main_module)

        assert main_module.settings.port == 3000
        assert main_module.settings.chroma_host == "localhost"
        assert main_module.settings.chroma_port == 8000


def test_ollama_defaults():
    import app.ollama.client as ollama_client

    try:
        with patch.dict(os.environ, {}, clear=True):
            importlib.reload(ollama_client)

            assert ollama_client.BASE_URL == "http://localhost:11434"
            assert ollama_client.is_external_api_enabled() is False
    finally:
        importlib.reload(ollama_client)
