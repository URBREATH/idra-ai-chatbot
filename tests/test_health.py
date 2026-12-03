from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from pymongo.errors import PyMongoError

from app.main import app


def _http_client(status_by_url):
    """Build an httpx.AsyncClient stand-in whose GET status depends on the URL."""

    async def _get(url, headers=None):
        response = MagicMock()
        response.status_code = status_by_url(url)
        return response

    http = AsyncMock()
    http.get.side_effect = _get
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=http)
    context.__aexit__ = AsyncMock(return_value=False)
    return context


def _patch_dependencies(chroma_status=200, ollama_status=200, mongo_up=True, mysql_up=True):
    """Patch every external dependency used by GET /health."""
    mongo_client = MagicMock()
    if mongo_up:
        mongo_client.admin.command.return_value = {"ok": 1}
    else:
        mongo_client.admin.command.side_effect = PyMongoError("mongo down")

    def status_for(url):
        if "heartbeat" in url:
            return chroma_status
        return ollama_status

    return [
        patch("app.main.MongoClient", return_value=mongo_client),
        patch("app.main.httpx.AsyncClient", return_value=_http_client(status_for)),
        patch("app.main.uses_mysql", return_value=True),
        patch("app.mysql.client.ping_sync", return_value=mysql_up),
        patch("app.ollama.client.is_external_api_enabled", return_value=False),
        patch("app.main.tracing.enabled", return_value=False),
    ]


def _run_health(**kwargs):
    patches = _patch_dependencies(**kwargs)
    for p in patches:
        p.start()
    try:
        # Do not use TestClient as a context manager: /health does not need the
        # application lifespan (which would touch MongoDB).
        return TestClient(app).get("/health")
    finally:
        for p in reversed(patches):
            p.stop()


def test_health_endpoint_reports_up_when_dependencies_are_reachable():
    response = _run_health()

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "UP"
    assert body["mongo"] == "UP"
    assert body["chroma"] == "UP"
    assert body["ollama"] == "UP"
    assert body["mysql"] == "UP"
    assert body["langfuse"] == "DISABLED"


def test_health_response_structure():
    response = _run_health()
    data = response.json()

    for key in ("status", "mongo", "chroma", "ollama", "mysql", "langfuse"):
        assert key in data


def test_health_endpoint_returns_503_when_a_dependency_is_down():
    response = _run_health(chroma_status=503)

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "UNREACHABLE"
    assert body["chroma"] == "DOWN"
    assert body["mongo"] == "UP"


def test_health_endpoint_returns_503_when_mongo_is_down():
    response = _run_health(mongo_up=False)

    assert response.status_code == 503
    assert response.json()["mongo"] == "DOWN"


def test_health_endpoint_reports_mysql_only_when_enabled():
    response = _run_health()
    assert "mysql" in response.json()

    patches = _patch_dependencies()
    # replace uses_mysql with False
    patches[2] = patch("app.main.uses_mysql", return_value=False)
    for p in patches:
        p.start()
    try:
        data = TestClient(app).get("/health").json()
    finally:
        for p in reversed(patches):
            p.stop()

    assert "mysql" not in data
