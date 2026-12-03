from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main

ROOT = Path(__file__).resolve().parents[1]


def test_cors_defaults_to_no_cross_origin_and_credentials(monkeypatch):
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.delenv("CORS_ALLOW_CREDENTIALS", raising=False)

    origins, credentials = main._cors_config()

    assert origins == []
    assert credentials is True


def test_cors_origins_are_parsed_and_normalized(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", " https://a.example.com/ , https://b.example.com ")

    origins, _ = main._cors_config()

    assert origins == ["https://a.example.com", "https://b.example.com"]


def test_cors_rejects_wildcard_with_credentials(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "*")
    monkeypatch.setenv("CORS_ALLOW_CREDENTIALS", "true")

    with pytest.raises(RuntimeError):
        main.validate_cors_configuration()


def test_cors_allows_wildcard_without_credentials(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "*")
    monkeypatch.setenv("CORS_ALLOW_CREDENTIALS", "false")

    main.validate_cors_configuration()


def test_default_app_does_not_allow_cross_origin_requests():
    response = TestClient(main.app).options(
        "/chat",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )

    assert "access-control-allow-origin" not in {k.lower() for k in response.headers}


def test_dockerfile_runs_as_non_root():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "USER app" in dockerfile
    assert "--chown=app:app" in dockerfile
    assert "useradd" in dockerfile


def test_compose_does_not_use_env_test_and_adds_nginx():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert ".env.test" not in compose
    assert "nginx:" in compose
    assert "ingestion-worker:" in compose
    assert "app.ingestion.worker" in compose
    assert "deploy/nginx/nginx.conf" in compose
    assert "deploy/nginx/certs" in compose
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose


def test_nginx_terminates_tls_and_rate_limits():
    config = (ROOT / "deploy" / "nginx" / "nginx.conf").read_text(encoding="utf-8")

    assert "ssl_certificate" in config
    assert "Strict-Transport-Security" in config
    assert "limit_req_zone" in config
    assert "location = /chat" in config
    assert "proxy_pass http://idra_app" in config


def test_env_example_keeps_langfuse_otel_sdk_enabled():
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assignments = {
        line.strip()
        for line in env_example.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }

    assert "OTEL_SDK_DISABLED=false" in assignments
    assert "OTEL_SDK_DISABLED=true" not in assignments
