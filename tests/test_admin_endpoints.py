from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.main import app


def _client():
    return TestClient(app)


def test_admin_ingestion_run_requires_valid_admin_token(admin_token):
    client = _client()

    missing = client.post("/admin/ingestion/run", json={"fullReindex": False})
    wrong = client.post(
        "/admin/ingestion/run",
        json={"fullReindex": False},
        headers={"Authorization": "Bearer definitely-not-the-token"},
    )

    assert missing.status_code == 401
    assert wrong.status_code == 403


def test_admin_ingestion_run_accepts_valid_token_and_waits(admin_token):
    status = MagicMock(running=False, sources=["mysql"])
    with patch("app.main.get_ingestion_status", new=AsyncMock(return_value=status)), \
         patch("app.main.has_active_job", new=AsyncMock(return_value=False)), \
         patch("app.main._missing_models", new=AsyncMock(return_value=[])), \
         patch("app.main.ingest_tenant", new=AsyncMock(return_value={"processed": 7})) as ingest:
        response = _client().post(
            "/admin/ingestion/run",
            json={"fullReindex": False, "wait": True},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

    assert response.status_code == 200
    assert response.json() == {"status": "completed", "result": {"processed": 7}}
    ingest.assert_awaited_once_with("default-tenant", full_reindex=False)


def test_admin_ingestion_run_enqueues_a_job(admin_token):
    status = MagicMock(running=False, sources=["mysql"])
    with patch("app.main.get_ingestion_status", new=AsyncMock(return_value=status)), \
         patch("app.main.has_active_job", new=AsyncMock(return_value=False)), \
         patch("app.main._missing_models", new=AsyncMock(return_value=[])), \
         patch("app.main.enqueue_ingestion_job",
               new=AsyncMock(return_value="job-1")) as enqueue:
        response = _client().post(
            "/admin/ingestion/run",
            json={"fullReindex": False},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "started"
    assert body["job_id"] == "job-1"
    enqueue.assert_awaited_once_with("default-tenant", False)


def test_admin_ingestion_run_rejects_when_already_running(admin_token):
    status = MagicMock(running=True, sources=["mysql"])
    with patch("app.main.get_ingestion_status", new=AsyncMock(return_value=status)):
        response = _client().post(
            "/admin/ingestion/run",
            json={"fullReindex": False},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

    assert response.status_code == 409


def test_admin_ingestion_run_rejects_when_a_job_is_already_queued(admin_token):
    status = MagicMock(running=False, sources=["mysql"])
    with patch("app.main.get_ingestion_status", new=AsyncMock(return_value=status)), \
         patch("app.main.has_active_job", new=AsyncMock(return_value=True)):
        response = _client().post(
            "/admin/ingestion/run",
            json={"fullReindex": False},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

    assert response.status_code == 409


def test_ingestion_status_returns_the_expected_structure(admin_token):
    from datetime import datetime, timezone

    started = datetime(2024, 1, 1, tzinfo=timezone.utc)
    status = MagicMock(
        running=True,
        processed=534,
        remaining=231,
        last_ingestion=started,
        start_time=started,
        sources=["mysql", "mongo_nbs"],
        last_result={"processed": 10},
        last_error=None,
    )
    with patch("app.main.get_ingestion_status", new=AsyncMock(return_value=status)):
        response = _client().get(
            "/admin/ingestion/status",
            headers={"Authorization": f"Bearer {admin_token}"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["running"] is True
    assert body["processed"] == 534
    assert body["remaining"] == 231
    assert body["sources"] == ["mysql", "mongo_nbs"]
    assert body["last_ingestion"] == started.isoformat()
    assert body["last_result"] == {"processed": 10}


def test_feedback_accepts_valid_rating_and_rejects_invalid_one(admin_token):
    db = MagicMock()
    collection = MagicMock()
    collection.insert_one = AsyncMock()
    db.__getitem__.return_value = collection

    headers = {"Authorization": f"Bearer {admin_token}"}
    with patch("app.main.get_database", return_value=db), \
         patch("app.main.tracing.create_score", return_value=True):
        client = _client()
        positive = client.post(
            "/chat/feedback",
            json={"conversationId": "conv-1", "rating": "positive", "traceId": "a" * 32},
            headers=headers,
        )
        invalid = client.post(
            "/chat/feedback",
            json={"conversationId": "conv-1", "rating": "meh"},
            headers=headers,
        )

    assert positive.status_code == 200
    assert positive.json()["status"] == "received"
    collection.insert_one.assert_awaited_once()

    inserted = collection.insert_one.await_args.args[0]
    assert inserted["conversationId"] == "conv-1"
    assert inserted["rating"] == "positive"
    assert inserted["userId"] == "admin"
    assert inserted["tenantId"] == "default-tenant"
    assert inserted["expiresAt"] > inserted["createdAt"]

    assert invalid.status_code == 422


def test_admin_ingestion_status_requires_admin_token(admin_token):
    client = _client()

    missing = client.get("/admin/ingestion/status")
    wrong = client.get(
        "/admin/ingestion/status",
        headers={"Authorization": "Bearer wrong-token"},
    )

    assert missing.status_code == 401
    assert wrong.status_code == 403


def test_metrics_requires_admin_token(admin_token):
    client = _client()

    missing = client.get("/metrics")
    authorized = client.get("/metrics", headers={"Authorization": f"Bearer {admin_token}"})

    assert missing.status_code == 401
    assert authorized.status_code == 200
    assert "chat_requests" in authorized.json()


def test_users_me_returns_the_authenticated_context(admin_token):
    response = _client().get("/users/me", headers={"Authorization": f"Bearer {admin_token}"})

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == "admin"
    assert body["roles"] == ["ADMIN"]
    assert body["tenantId"] == "default-tenant"


def test_models_requires_authentication(admin_token):
    from unittest.mock import AsyncMock

    with patch(
        "app.chat.controllers.chat_controller.ollama_client.list_models",
        new=AsyncMock(return_value=["llama3"]),
    ):
        client = _client()
        missing = client.get("/models")
        authorized = client.get("/models", headers={"Authorization": f"Bearer {admin_token}"})

    assert missing.status_code == 401
    assert authorized.status_code == 200
    assert authorized.json() == {"models": ["llama3"]}
