import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

from app import auth

ISSUER = "https://keycloak.test/realms/master"
AUDIENCE = "chatbot-client"


def _generate_keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


@pytest.fixture(scope="module")
def rsa_keys():
    return _generate_keypair()


def _token(private_pem, **overrides):
    now = int(time.time())
    payload = {
        "sub": "user-123",
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 300,
        "tenant_id": "tenant-a",
        "realm_access": {"roles": ["USER"]},
        "resource_access": {AUDIENCE: {"roles": ["ADMIN"]}},
    }
    payload.update(overrides)
    return jwt.encode(payload, private_pem, algorithm="RS256", headers={"kid": "test-key"})


@pytest.fixture
def keycloak_env(monkeypatch, rsa_keys):
    _, public_pem = rsa_keys
    monkeypatch.setenv("AUTH_MODE", "keycloak")
    monkeypatch.setenv("KEYCLOAK_ISSUER", ISSUER)
    monkeypatch.setenv("KEYCLOAK_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("KEYCLOAK_CLIENT_ID", AUDIENCE)
    monkeypatch.setenv("KEYCLOAK_PUBLIC_KEY", public_pem)
    monkeypatch.delenv("KEYCLOAK_JWKS_URL", raising=False)
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    auth.reset_jwks_cache()
    yield
    auth.reset_jwks_cache()


def test_keycloak_token_is_verified_and_context_extracted(keycloak_env, rsa_keys):
    private_pem, _ = rsa_keys

    user = auth.get_current_user(f"Bearer {_token(private_pem)}")

    assert user.user_id == "user-123"
    assert user.tenant_id == "tenant-a"
    assert user.auth_method == "keycloak"
    assert "USER" in user.roles
    assert "ADMIN" in user.roles


def test_keycloak_token_without_tenant_claim_is_rejected(keycloak_env, rsa_keys):
    private_pem, _ = rsa_keys
    token = _token(private_pem, tenant_id="")

    with pytest.raises(HTTPException) as exc:
        auth.get_current_user(f"Bearer {token}")

    assert exc.value.status_code == 403
    assert "tenant_id" in exc.value.detail


def test_tenant_claim_name_is_configurable(keycloak_env, rsa_keys, monkeypatch):
    private_pem, _ = rsa_keys
    monkeypatch.setenv("KEYCLOAK_TENANT_CLAIM", "tenant")
    token = _token(private_pem, tenant="tenant-b")

    user = auth.get_current_user(f"Bearer {token}")

    assert user.tenant_id == "tenant-b"


def test_token_signed_with_another_key_is_rejected(keycloak_env):
    other_private_pem, _ = _generate_keypair()
    token = _token(other_private_pem)

    with pytest.raises(HTTPException) as exc:
        auth.get_current_user(f"Bearer {token}")

    assert exc.value.status_code == 403


def test_expired_token_is_rejected(keycloak_env, rsa_keys):
    private_pem, _ = rsa_keys
    now = int(time.time())
    token = _token(private_pem, iat=now - 3600, exp=now - 60)

    with pytest.raises(HTTPException) as exc:
        auth.get_current_user(f"Bearer {token}")

    assert exc.value.status_code == 401


def test_wrong_audience_is_rejected(keycloak_env, rsa_keys):
    private_pem, _ = rsa_keys
    token = _token(private_pem, aud="another-client")

    with pytest.raises(HTTPException) as exc:
        auth.get_current_user(f"Bearer {token}")

    assert exc.value.status_code == 403


def test_require_admin_user_accepts_admin_role(keycloak_env):
    user = auth.UserContext(user_id="u", tenant_id="t", roles=["ADMIN"])

    assert auth.require_admin_user(user) is user


def test_require_admin_user_rejects_non_admin_role(keycloak_env):
    user = auth.UserContext(user_id="u", tenant_id="t", roles=["USER"])

    with pytest.raises(HTTPException) as exc:
        auth.require_admin_user(user)

    assert exc.value.status_code == 403


def test_admin_token_fallback_works_in_both_mode(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "both")
    monkeypatch.setenv("ADMIN_TOKEN", "super-secret")
    monkeypatch.delenv("KEYCLOAK_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("KEYCLOAK_JWKS_URL", raising=False)
    monkeypatch.delenv("KEYCLOAK_ISSUER", raising=False)
    monkeypatch.delenv("KEYCLOAK_URL", raising=False)

    user = auth.get_current_user("Bearer super-secret")

    assert user.user_id == "admin"
    assert user.auth_method == "admin_token"
    assert user.is_admin() is True


def test_wrong_token_in_both_mode_without_keycloak_is_rejected(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "both")
    monkeypatch.setenv("ADMIN_TOKEN", "super-secret")
    monkeypatch.delenv("KEYCLOAK_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("KEYCLOAK_JWKS_URL", raising=False)
    monkeypatch.delenv("KEYCLOAK_ISSUER", raising=False)
    monkeypatch.delenv("KEYCLOAK_URL", raising=False)

    with pytest.raises(HTTPException) as exc:
        auth.get_current_user("Bearer not-the-token")

    assert exc.value.status_code == 403


def test_missing_authorization_header_is_rejected():
    with pytest.raises(HTTPException) as exc:
        auth.get_current_user(None)

    assert exc.value.status_code == 401


def test_validate_auth_configuration_requires_issuer_in_keycloak_mode(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "keycloak")
    monkeypatch.delenv("KEYCLOAK_ISSUER", raising=False)
    monkeypatch.delenv("KEYCLOAK_URL", raising=False)
    monkeypatch.delenv("KEYCLOAK_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("KEYCLOAK_JWKS_URL", raising=False)

    with pytest.raises(RuntimeError):
        auth.validate_auth_configuration()


def test_validate_auth_configuration_accepts_issuer_only(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "keycloak")
    monkeypatch.setenv("KEYCLOAK_ISSUER", ISSUER)
    monkeypatch.delenv("KEYCLOAK_URL", raising=False)
    monkeypatch.delenv("KEYCLOAK_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("KEYCLOAK_JWKS_URL", raising=False)

    # JWKS URL is derived from the issuer, so configuration is valid.
    auth.validate_auth_configuration()


def test_validate_auth_configuration_accepts_static_key(keycloak_env):
    auth.validate_auth_configuration()


def test_validate_auth_configuration_rejects_invalid_mode(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "magic")

    with pytest.raises(RuntimeError):
        auth.validate_auth_configuration()
