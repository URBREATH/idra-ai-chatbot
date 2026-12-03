"""Authentication and authorization for the Idra AI Chatbot.

Two authentication methods are supported, controlled by ``AUTH_MODE``:

* ``keycloak``   - only verified Keycloak JWT access tokens are accepted.
* ``admin_token``- only the legacy static ``ADMIN_TOKEN`` is accepted.
* ``both``       - Keycloak JWT for users, ``ADMIN_TOKEN`` kept as a fallback
                   for development/administration (default).

Keycloak tokens are ALWAYS verified against the realm JWKS (or a static PEM
public key). There is no "decode without verification" path anymore.

Relevant environment variables::

    AUTH_MODE=both|keycloak|admin_token
    ADMIN_TOKEN=<static admin token>
    KEYCLOAK_ISSUER=https://keycloak.example.com/realms/master
    KEYCLOAK_JWKS_URL=            # optional, derived from the issuer
    KEYCLOAK_PUBLIC_KEY=          # optional static PEM alternative to JWKS
    KEYCLOAK_AUDIENCE=chatbot-client
    KEYCLOAK_CLIENT_ID=           # optional, for resource_access roles
    KEYCLOAK_TENANT_CLAIM=tenant_id
    KEYCLOAK_ADMIN_ROLE=ADMIN
    KEYCLOAK_LEEWAY=10
"""
import hmac
import logging
import os
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import Depends, Header, HTTPException

logger = logging.getLogger(__name__)

VALID_AUTH_MODES = {"both", "keycloak", "admin_token"}
KEYCLOAK_ALGORITHMS = ["RS256"]


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class AuthSettings:
    mode: str
    admin_token: str | None
    issuer: str | None
    jwks_url: str | None
    public_key: str | None
    audience: str | None
    client_id: str | None
    tenant_claim: str
    admin_role: str
    leeway: int

    @property
    def keycloak_configured(self) -> bool:
        return bool(self.jwks_url or self.public_key)


@dataclass
class UserContext:
    user_id: str
    tenant_id: str | None
    roles: list[str] = field(default_factory=list)
    claims: dict[str, Any] = field(default_factory=dict)
    auth_method: str = "keycloak"

    def is_admin(self, admin_role: str | None = None) -> bool:
        role = admin_role or get_auth_settings().admin_role
        return self.auth_method == "admin_token" or role in self.roles


def get_auth_settings() -> AuthSettings:
    """Read authentication settings from the environment at call time.

    Reading at call time (instead of import time) keeps tests and local
    development predictable without reloading modules.
    """
    mode = (_env("AUTH_MODE", "both").lower() or "both")
    issuer = _env("KEYCLOAK_ISSUER").rstrip("/")
    if not issuer:
        keycloak_url = _env("KEYCLOAK_URL").rstrip("/")
        realm = _env("KEYCLOAK_REALM", "master")
        if keycloak_url:
            issuer = f"{keycloak_url}/realms/{realm}"

    jwks_url = _env("KEYCLOAK_JWKS_URL")
    public_key = _env("KEYCLOAK_PUBLIC_KEY").replace("\\n", "\n") or None
    if not jwks_url and issuer and not public_key:
        jwks_url = f"{issuer}/protocol/openid-connect/certs"

    audience = _env("KEYCLOAK_AUDIENCE") or None
    client_id = _env("KEYCLOAK_CLIENT_ID") or audience

    try:
        leeway = int(_env("KEYCLOAK_LEEWAY", "10"))
    except ValueError:
        leeway = 10

    return AuthSettings(
        mode=mode,
        admin_token=_env("ADMIN_TOKEN") or None,
        issuer=issuer or None,
        jwks_url=jwks_url or None,
        public_key=public_key,
        audience=audience,
        client_id=client_id,
        tenant_claim=_env("KEYCLOAK_TENANT_CLAIM", "tenant_id") or "tenant_id",
        admin_role=_env("KEYCLOAK_ADMIN_ROLE", "ADMIN") or "ADMIN",
        leeway=leeway,
    )


def validate_auth_configuration() -> None:
    """Fail fast when a production-only auth mode is not configured.

    ``AUTH_MODE=keycloak`` is the production setting and must have a verifier
    (JWKS or static public key) plus an expected issuer. ``AUTH_MODE=both``
    only warns, so local development keeps working with ``ADMIN_TOKEN``.
    """
    settings = get_auth_settings()

    if settings.mode not in VALID_AUTH_MODES:
        raise RuntimeError(
            f"Invalid AUTH_MODE='{settings.mode}'. Expected one of {sorted(VALID_AUTH_MODES)}."
        )

    if settings.mode == "keycloak":
        if not settings.keycloak_configured:
            raise RuntimeError(
                "AUTH_MODE=keycloak requires KEYCLOAK_ISSUER + KEYCLOAK_JWKS_URL "
                "(or KEYCLOAK_PUBLIC_KEY)."
            )
        if not settings.issuer:
            raise RuntimeError("AUTH_MODE=keycloak requires KEYCLOAK_ISSUER.")
    elif settings.mode == "both":
        if not settings.keycloak_configured:
            logger.warning(
                "Keycloak is not configured: only ADMIN_TOKEN authentication is available. "
                "Set KEYCLOAK_ISSUER (or KEYCLOAK_JWKS_URL) to enable JWT users."
            )
        elif not settings.issuer:
            logger.warning(
                "KEYCLOAK_ISSUER is not set: JWT issuer will not be validated."
            )

    if settings.mode in ("both", "admin_token") and not settings.admin_token:
        logger.warning("ADMIN_TOKEN is not set: admin token authentication is disabled.")


# ---------------------------------------------------------------------------
# JWKS client cache
# ---------------------------------------------------------------------------
_JWKS_CLIENTS: dict[str, jwt.PyJWKClient] = {}


def _jwks_client(url: str) -> jwt.PyJWKClient:
    client = _JWKS_CLIENTS.get(url)
    if client is None:
        client = jwt.PyJWKClient(url, cache_keys=True, lifespan=300)
        _JWKS_CLIENTS[url] = client
    return client


def reset_jwks_cache() -> None:
    """Clear the JWKS client cache (used by tests)."""
    _JWKS_CLIENTS.clear()


# ---------------------------------------------------------------------------
# Token helpers
# ---------------------------------------------------------------------------
def _bearer_token(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    return token


def _signing_key(token: str, settings: AuthSettings):
    if settings.jwks_url:
        try:
            return _jwks_client(settings.jwks_url).get_signing_key_from_jwt(token).key
        except jwt.PyJWKClientError as exc:
            logger.warning("Unable to resolve Keycloak signing key: %s", exc)
            raise HTTPException(status_code=401, detail="Unable to resolve token signing key")
        except jwt.InvalidTokenError as exc:
            logger.warning("Invalid token header: %s", exc)
            raise HTTPException(status_code=401, detail="Invalid token")
    if settings.public_key:
        return settings.public_key
    raise HTTPException(status_code=503, detail="Keycloak authentication is not configured")


def _decode_keycloak_token(token: str, settings: AuthSettings) -> dict[str, Any]:
    key = _signing_key(token, settings)
    try:
        return jwt.decode(
            token,
            key,
            algorithms=KEYCLOAK_ALGORITHMS,
            audience=settings.audience,
            issuer=settings.issuer,
            leeway=settings.leeway,
            options={
                "require": ["exp", "iat", "sub"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_iat": True,
                "verify_aud": bool(settings.audience),
                "verify_iss": bool(settings.issuer),
            },
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidAudienceError:
        raise HTTPException(status_code=403, detail="Invalid token audience")
    except jwt.InvalidIssuerError:
        raise HTTPException(status_code=403, detail="Invalid token issuer")
    except jwt.InvalidTokenError as exc:
        logger.warning("Invalid Keycloak token: %s", exc)
        raise HTTPException(status_code=403, detail="Invalid token")


def _extract_roles(claims: dict[str, Any], client_id: str | None) -> list[str]:
    roles: set[str] = set()

    realm_access = claims.get("realm_access")
    if isinstance(realm_access, dict):
        roles.update(str(role) for role in (realm_access.get("roles") or []))

    resource_access = claims.get("resource_access")
    if isinstance(resource_access, dict):
        clients = [client_id] if client_id else list(resource_access.keys())
        for cid in clients:
            entry = resource_access.get(cid)
            if isinstance(entry, dict):
                roles.update(str(role) for role in (entry.get("roles") or []))

    # Some realms map a flat top-level "roles" claim instead.
    top_level = claims.get("roles")
    if isinstance(top_level, list):
        roles.update(str(role) for role in top_level)

    return sorted(roles)


def _extract_tenant(claims: dict[str, Any], claim_name: str) -> str | None:
    value = claims.get(claim_name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _admin_token_context(token: str, settings: AuthSettings) -> UserContext:
    if not settings.admin_token:
        raise HTTPException(status_code=401, detail="Admin token not configured")
    if not hmac.compare_digest(token, settings.admin_token):
        raise HTTPException(status_code=403, detail="Invalid admin token")
    return UserContext(
        user_id="admin",
        tenant_id=None,
        roles=[settings.admin_role],
        claims={},
        auth_method="admin_token",
    )


def get_current_user(authorization: str | None = Header(default=None)) -> UserContext:
    """FastAPI dependency: authenticate the caller and return its context.

    * In ``both``/``admin_token`` modes a matching ``ADMIN_TOKEN`` is accepted.
    * Otherwise the bearer token is treated as a Keycloak JWT and its
      signature, issuer, audience, expiry and required claims are verified.
    * The tenant is read from ``KEYCLOAK_TENANT_CLAIM`` and is mandatory.
    """
    settings = get_auth_settings()
    token = _bearer_token(authorization)

    if settings.mode in ("both", "admin_token") and settings.admin_token:
        if hmac.compare_digest(token, settings.admin_token):
            return _admin_token_context(token, settings)

    if settings.mode == "admin_token":
        raise HTTPException(status_code=403, detail="Invalid admin token")

    if settings.mode == "both" and not settings.keycloak_configured:
        # No Keycloak verifier configured: the only accepted credential is the
        # ADMIN_TOKEN handled above, so a different token is simply invalid.
        raise HTTPException(status_code=403, detail="Invalid admin token")

    claims = _decode_keycloak_token(token, settings)

    user_id = claims.get("sub")
    if not isinstance(user_id, str) or not user_id:
        raise HTTPException(status_code=403, detail="Token missing 'sub' claim")

    tenant_id = _extract_tenant(claims, settings.tenant_claim)
    if not tenant_id:
        raise HTTPException(
            status_code=403,
            detail=f"Token missing '{settings.tenant_claim}' claim",
        )

    return UserContext(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=_extract_roles(claims, settings.client_id),
        claims=claims,
        auth_method="keycloak",
    )


def require_admin_user(user: UserContext = Depends(get_current_user)) -> UserContext:
    """FastAPI dependency: require the configured admin role (or ADMIN_TOKEN)."""
    settings = get_auth_settings()
    if not user.is_admin(settings.admin_role):
        raise HTTPException(status_code=403, detail="Admin role required")
    return user


# ---------------------------------------------------------------------------
# Backwards-compatible helpers
# ---------------------------------------------------------------------------
def extract_user_id_from_keycloak_token(authorization: str | None = Header(default=None)) -> str:
    """Return the authenticated user id (``sub`` for Keycloak tokens)."""
    return get_current_user(authorization).user_id


def require_admin_authorization(authorization: str | None = Header(default=None)) -> str:
    """Deprecated alias kept for compatibility. Prefer ``require_admin_user``."""
    user = get_current_user(authorization)
    if not user.is_admin():
        raise HTTPException(status_code=403, detail="Admin role required")
    return user.user_id
