"""
Cognito JWT Authentication Middleware

Validates JWT access tokens from AWS Cognito. Skipped entirely in non-production
environments (KERYX_ENVIRONMENT != production).
"""

import os
import time
from typing import Any, cast

from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
import httpx
import jwt
from fastapi import HTTPException, Request

# JWKS cache — fetched once per process lifetime (keys rotate rarely)
_jwks_cache: dict[str, Any] | None = None
_jwks_fetched_at: float = 0
_JWKS_CACHE_TTL = 3600  # Re-fetch keys every hour


def _is_production() -> bool:
    return os.environ.get("KERYX_ENVIRONMENT") == "production"


def _get_cognito_config() -> tuple[str, str, str]:
    """Return (issuer_url, client_id, jwks_url)."""
    pool_id = os.environ.get("COGNITO_USER_POOL_ID", "")
    client_id = os.environ.get("COGNITO_CLIENT_ID", "")
    region = os.environ.get("COGNITO_REGION", "us-west-2")

    issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
    jwks_url = f"{issuer}/.well-known/jwks.json"
    return issuer, client_id, jwks_url


async def _get_jwks() -> dict[str, Any]:
    """Fetch and cache JWKS from Cognito."""
    global _jwks_cache, _jwks_fetched_at

    now = time.time()
    if _jwks_cache is not None and (now - _jwks_fetched_at) < _JWKS_CACHE_TTL:
        return _jwks_cache

    _, _, jwks_url = _get_cognito_config()
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(jwks_url)
        response.raise_for_status()
        _jwks_cache = response.json()
        _jwks_fetched_at = now

    assert _jwks_cache is not None
    return _jwks_cache


def _decode_token(token: str, jwks: dict[str, Any], issuer: str, client_id: str) -> dict[str, Any]:
    """Decode and validate a Cognito JWT access token."""
    # Get the key ID from the token header
    unverified_header = jwt.get_unverified_header(token)
    kid = unverified_header.get("kid")

    matching_key = None
    for key in jwks.get("keys", []):
        if key["kid"] == kid:
            matching_key = key
            break

    if matching_key is None:
        raise jwt.InvalidTokenError("No matching key found in JWKS")

    public_key = jwt.algorithms.RSAAlgorithm.from_jwk(matching_key)

    # from_jwk returns RSAPrivateKey | RSAPublicKey, but JWKS keys are always public
    claims: dict[str, Any] = jwt.decode(
        token,
        cast("RSAPublicKey", public_key),
        algorithms=["RS256"],
        issuer=issuer,
        options={"require": ["exp", "iss", "token_use", "client_id"]},
    )
    return claims


# Paths that never require authentication (even in production)
_PUBLIC_PATHS = frozenset(
    {
        "/health",
        "/docs",
        "/openapi.json",
        "/redoc",
        "/alerts/check-qual-data",
        "/alerts/check-indicators-health",
        "/backtest/hls-backfill",
    }
)

# Path prefixes that never require auth (internal-use endpoints)
_PUBLIC_PREFIXES = ("/health", "/tts/")


def _is_public_path(path: str) -> bool:
    """Check if the request path is public (no auth required)."""
    return path in _PUBLIC_PATHS or path.startswith(_PUBLIC_PREFIXES)


async def require_auth(request: Request) -> None:
    """FastAPI dependency that enforces Cognito JWT auth in production.

    In non-production environments, this is a no-op.
    """
    if not _is_production():
        return

    if _is_public_path(request.url.path):
        return

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")

    token = auth_header[7:]  # Strip "Bearer "

    try:
        jwks = await _get_jwks()
        issuer, client_id, _ = _get_cognito_config()
        claims = _decode_token(token, jwks, issuer, client_id)

        # Verify token_use and client_id
        if claims.get("token_use") != "access":
            raise jwt.InvalidTokenError("Invalid token_use")
        if claims.get("client_id") != client_id:
            raise jwt.InvalidTokenError("Invalid client_id")

    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError as e:
        raise HTTPException(status_code=401, detail=f"Invalid token: {e}")
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="Auth service unavailable")


async def validate_ws_token(token: str) -> bool:
    """Validate a JWT for WebSocket connections. Returns True if valid."""
    if not _is_production():
        return True

    if not token:
        return False

    try:
        jwks = await _get_jwks()
        issuer, client_id, _ = _get_cognito_config()
        claims = _decode_token(token, jwks, issuer, client_id)
        return claims.get("token_use") == "access" and claims.get("client_id") == client_id
    except (jwt.InvalidTokenError, httpx.HTTPError):
        return False
