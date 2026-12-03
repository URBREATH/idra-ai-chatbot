"""Shared pytest fixtures.

Keep this file small and correct: only fixtures that are actually reused.

Notes on the previous version:
- it defined a custom ``event_loop`` fixture, which recent pytest-asyncio
  versions ignore/deprecate (``asyncio_mode = auto`` already manages loops);
- it defined Ollama/Mongo mocks that no longer matched the real client
  signatures (e.g. ``/api/embed`` vs ``/embeddings``), so they were unused and
  misleading.

Tests now mock the exact call sites they exercise, keeping each test explicit.
"""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    """A plain TestClient (lifespan is only executed when used as a context manager)."""
    from app.main import app

    return TestClient(app)


@pytest.fixture
def admin_token(monkeypatch):
    """Configure a known ADMIN_TOKEN for tests that exercise admin endpoints."""
    token = "test-admin-token"
    monkeypatch.setenv("ADMIN_TOKEN", token)
    return token
