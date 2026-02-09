"""
Schwab OAuth Handler for Keryx

Add this to your Keryx FastAPI app to handle the OAuth callback.

Usage:
1. Add your Schwab credentials to .env
2. Import and include the router in your main app
3. Visit /schwab/login to start the OAuth flow
4. Tokens are saved to schwab_tokens.json
"""

import base64
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional, cast

import pytz
import requests
from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse, RedirectResponse

from utils.exceptions import ConfigurationError, ExternalServiceError, ValidationError
from services.notification_service import notify
from utils.logger import log_error, log_warning, log_info

router = APIRouter(prefix="/schwab", tags=["Schwab"])

# =============================================================================
# Configuration - Set these in your .env file
# =============================================================================

SCHWAB_CLIENT_ID = os.getenv("SCHWAB_CLIENT_ID", "")
SCHWAB_CLIENT_SECRET = os.getenv("SCHWAB_CLIENT_SECRET", "")
SCHWAB_CALLBACK_URL = os.getenv("SCHWAB_CALLBACK_URL", "https://alerts.keryx.io/schwab/callback")
TOKEN_FILE = os.getenv("SCHWAB_TOKEN_FILE", "/app/data/schwab_tokens.json")

# Schwab OAuth endpoints
AUTH_URL = "https://api.schwabapi.com/v1/oauth/authorize"
TOKEN_URL = "https://api.schwabapi.com/v1/oauth/token"


# =============================================================================
# Token Management
# =============================================================================


def load_tokens() -> Optional[dict[str, Any]]:  # type: ignore[explicit-any]  # External API
    """Load tokens from file."""
    try:
        path = Path(TOKEN_FILE)
        if path.exists():
            with open(path, "r") as f:
                return cast(dict[str, Any], json.load(f))  # type: ignore[explicit-any]  # External API
    except (OSError, json.JSONDecodeError) as e:
        log_error(f"Failed to load tokens: {e}")
    return None


def save_tokens(tokens: dict[str, Any]) -> None:  # type: ignore[explicit-any]  # External API
    """Save tokens to file with metadata in schwab-py format."""
    try:
        path = Path(TOKEN_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)

        now = datetime.now()

        # schwab-py expects this exact structure:
        # {
        #   "creation_timestamp": <float>,
        #   "token": { <OAuth data> }
        # }
        token_file = {
            "creation_timestamp": now.timestamp(),  # Required by schwab-py
            "token": tokens,  # Wrap OAuth data in 'token' key
        }

        # Add our own metadata for convenience (not used by schwab-py)
        token_file["saved_at"] = now.isoformat()
        token_file["expires_at"] = (
            now + timedelta(seconds=tokens.get("expires_in", 1800))
        ).isoformat()

        with open(path, "w") as f:
            json.dump(token_file, f, indent=2)

        log_info(f"Tokens saved to {path}")
    except Exception as e:
        log_error(f"Failed to save tokens: {e}")
        raise


def get_access_token() -> Optional[str]:
    """Get current access token, refreshing if needed."""
    token_file = load_tokens()
    if not token_file:
        return None

    # Extract OAuth data from wrapped format
    tokens: dict[str, Any] = token_file.get("token", {})  # type: ignore[explicit-any]  # External API

    # Check if expired
    expires_at = token_file.get("expires_at")
    if expires_at:
        exp_time = datetime.fromisoformat(str(expires_at))
        # Ensure timezone-aware comparison
        now = datetime.now(pytz.UTC) if exp_time.tzinfo else datetime.now()
        if now > exp_time - timedelta(minutes=5):
            # Refresh needed
            log_info("Access token expired, refreshing...")
            new_tokens = refresh_tokens(str(tokens.get("refresh_token", "")))
            if new_tokens:
                inner_tokens: dict[str, Any] = new_tokens.get("token", {})  # type: ignore[explicit-any]  # External API
                access_token = inner_tokens.get("access_token")
                return str(access_token) if access_token else None
            return None

    access_token = tokens.get("access_token")
    return str(access_token) if access_token else None


def refresh_tokens(refresh_token: str) -> Optional[dict[str, Any]]:  # type: ignore[explicit-any]  # External API
    """Use refresh token to get new access token."""
    if not SCHWAB_CLIENT_ID or not SCHWAB_CLIENT_SECRET:
        log_error("Schwab credentials not configured")
        return None

    credentials = f"{SCHWAB_CLIENT_ID}:{SCHWAB_CLIENT_SECRET}"
    encoded = base64.b64encode(credentials.encode()).decode()

    headers = {
        "Authorization": f"Basic {encoded}",
        "Content-Type": "application/x-www-form-urlencoded",
    }

    data = {"grant_type": "refresh_token", "refresh_token": refresh_token}

    try:
        response = requests.post(TOKEN_URL, headers=headers, data=data, timeout=10)

        if response.status_code != 200:
            log_error(f"Token refresh failed: {response.status_code}")
            notify("Schwab token refresh failed, re-authentication required")
            return None

        tokens: dict[str, Any] = cast(dict[str, Any], response.json())  # type: ignore[explicit-any]  # External API
        save_tokens(tokens)
        log_info("Tokens refreshed successfully")
        return tokens

    except requests.RequestException as e:
        log_error(f"Token refresh error: {e}")
        return None


# =============================================================================
# OAuth Routes
# =============================================================================


@router.get("/login")
async def schwab_login() -> RedirectResponse:
    """
    Start the Schwab OAuth flow.
    Redirects to Schwab's login page.
    """
    if not SCHWAB_CLIENT_ID:
        raise ConfigurationError(
            "SCHWAB_CLIENT_ID not configured. Add it to your .env file.",
            code="SCHWAB_NOT_CONFIGURED",
        )

    params = {
        "response_type": "code",
        "client_id": SCHWAB_CLIENT_ID,
        "redirect_uri": SCHWAB_CALLBACK_URL,
        "scope": "api",
    }

    auth_url = f"{AUTH_URL}?{'&'.join(f'{k}={v}' for k, v in params.items())}"
    return RedirectResponse(url=auth_url)


@router.get("/callback")
async def schwab_callback(
    code: str = Query(None, description="Authorization code from Schwab"),
    error: str = Query(None, description="Error from Schwab"),
    error_description: str = Query(None),
) -> HTMLResponse:
    """
    Handle OAuth callback from Schwab.
    Exchanges the authorization code for access/refresh tokens.
    """
    if error:
        log_error(f"Schwab OAuth error: {error} - {error_description}")
        return HTMLResponse(
            content=f"""
            <html>
            <head><title>Schwab Auth Error</title></head>
            <body style="font-family: system-ui; padding: 40px; max-width: 600px; margin: 0 auto;">
                <h1 style="color: #dc2626;">❌ Authentication Failed</h1>
                <p><strong>Error:</strong> {error}</p>
                <p><strong>Details:</strong> {error_description or "No details provided"}</p>
                <p><a href="/schwab/login">Try again</a></p>
            </body>
            </html>
        """,
            status_code=400,
        )

    if not code:
        raise ValidationError("No authorization code provided", code="MISSING_AUTH_CODE")

    if not SCHWAB_CLIENT_ID or not SCHWAB_CLIENT_SECRET:
        raise ConfigurationError("Schwab credentials not configured", code="SCHWAB_NOT_CONFIGURED")

    # Exchange code for tokens
    credentials = f"{SCHWAB_CLIENT_ID}:{SCHWAB_CLIENT_SECRET}"
    encoded = base64.b64encode(credentials.encode()).decode()

    headers = {
        "Authorization": f"Basic {encoded}",
        "Content-Type": "application/x-www-form-urlencoded",
    }

    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": SCHWAB_CALLBACK_URL}

    try:
        response = requests.post(TOKEN_URL, headers=headers, data=data, timeout=10)

        if response.status_code != 200:
            log_error(f"Token exchange failed: {response.status_code} - {response.text}")
            return HTMLResponse(
                content=f"""
                <html>
                <head><title>Token Exchange Failed</title></head>
                <body style="font-family: system-ui; padding: 40px; max-width: 600px; margin: 0 auto;">
                    <h1 style="color: #dc2626;">❌ Token Exchange Failed</h1>
                    <p><strong>Status:</strong> {response.status_code}</p>
                    <p><strong>Response:</strong></p>
                    <pre style="background: #f3f4f6; padding: 16px; overflow-x: auto;">{response.text}</pre>
                    <p><a href="/schwab/login">Try again</a></p>
                </body>
                </html>
            """,
                status_code=400,
            )

        tokens = response.json()
        save_tokens(tokens)

        return HTMLResponse(
            content=f"""
            <html>
            <head><title>Schwab Auth Success</title></head>
            <body style="font-family: system-ui; padding: 40px; max-width: 600px; margin: 0 auto;">
                <h1 style="color: #16a34a;">✅ Authentication Successful!</h1>
                <p>Your Schwab tokens have been saved.</p>
                <ul>
                    <li><strong>Access token expires in:</strong> {tokens.get("expires_in", "?")} seconds</li>
                    <li><strong>Token file:</strong> {TOKEN_FILE}</li>
                </ul>
                <p>You can now use the SPX options streamer.</p>
                <hr style="margin: 24px 0;">
                <p><a href="/schwab/status">Check token status</a></p>
            </body>
            </html>
        """
        )

    except requests.RequestException as e:
        log_error(f"Token exchange error: {e}")
        raise ExternalServiceError(
            f"Token exchange failed: {e}", code="TOKEN_EXCHANGE_FAILED"
        ) from e


@router.get("/status")
async def schwab_status() -> dict[str, object]:
    """Check the current status of Schwab tokens."""
    # First check if credentials are configured
    if not SCHWAB_CLIENT_ID or not SCHWAB_CLIENT_SECRET:
        return {
            "authenticated": False,
            "credentials_configured": False,
            "message": "Schwab API credentials not configured. Set SCHWAB_CLIENT_ID and SCHWAB_CLIENT_SECRET environment variables.",
        }

    token_file = load_tokens()

    if not token_file:
        return {
            "authenticated": False,
            "credentials_configured": True,
            "message": "No tokens found. Visit /schwab/login to authenticate.",
        }

    # Extract OAuth data from wrapped format
    tokens = token_file.get("token", {})
    expires_at = token_file.get("expires_at")
    saved_at = token_file.get("saved_at")

    # Check if expired by timestamp
    if expires_at:
        if datetime.now() > datetime.fromisoformat(expires_at):
            return {
                "authenticated": False,
                "credentials_configured": True,
                "expired": True,
                "message": "Token expired based on timestamp. Re-authentication required.",
            }

    # Actually test the token by trying to use schwab-py client
    # This will catch cases where the refresh token itself is invalid
    try:
        from schwab import auth

        # Try to create client - this will trigger token refresh if needed
        test_client = auth.client_from_token_file(
            TOKEN_FILE, SCHWAB_CLIENT_ID, SCHWAB_CLIENT_SECRET
        )
        # Try a simple API call to verify it works
        try:
            response = test_client.get_quote("$SPX")
            if response.status_code != 200:
                log_warning(f"Schwab API test call failed: {response.status_code}")
                return {
                    "authenticated": False,
                    "credentials_configured": True,
                    "expired": True,
                    "message": "Schwab API test failed. Re-authentication required.",
                }
        except Exception as api_error:  # noqa: BLE001 - catch-all for external API
            log_error(f"Schwab API test call error: {api_error}")
            # Check if it's an OAuth error
            if "refresh_token_authentication_error" in str(api_error) or "OAuthError" in str(
                type(api_error).__name__
            ):
                return {
                    "authenticated": False,
                    "credentials_configured": True,
                    "expired": True,
                    "message": "Refresh token invalid. Re-authentication required.",
                }
            # Other API errors might be temporary
            return {
                "authenticated": True,
                "credentials_configured": True,
                "expired": False,
                "saved_at": saved_at,
                "expires_at": expires_at,
                "has_refresh_token": "refresh_token" in tokens,
                "message": f"Token exists but API test failed: {str(api_error)}",
            }
    except Exception as e:  # noqa: BLE001 - catch-all for token validation
        log_error(f"Token validation failed: {e}")
        # Check if it's an OAuth error
        if "refresh_token_authentication_error" in str(e) or "OAuthError" in str(type(e).__name__):
            return {
                "authenticated": False,
                "credentials_configured": True,
                "expired": True,
                "message": "Refresh token invalid. Re-authentication required.",
            }
        return {
            "authenticated": False,
            "credentials_configured": True,
            "expired": True,
            "message": f"Token validation failed: {str(e)}. Re-authentication required.",
        }

    return {
        "authenticated": True,
        "credentials_configured": True,
        "expired": False,
        "saved_at": saved_at,
        "expires_at": expires_at,
        "has_refresh_token": "refresh_token" in tokens,
        "message": "Token valid and working",
    }


@router.post("/refresh")
async def schwab_refresh() -> dict[str, object]:
    """Manually trigger a token refresh."""
    token_file = load_tokens()

    if not token_file:
        raise ValidationError(
            "No tokens found. Visit /schwab/login to authenticate.",
            code="NO_TOKENS",
        )

    tokens = token_file.get("token", {})
    if "refresh_token" not in tokens:
        raise ValidationError(
            "No refresh token available. Visit /schwab/login to authenticate.",
            code="NO_REFRESH_TOKEN",
        )

    new_token_file = refresh_tokens(tokens["refresh_token"])

    if not new_token_file:
        raise ExternalServiceError("Token refresh failed", code="TOKEN_REFRESH_FAILED")

    return {
        "success": True,
        "expires_at": new_token_file.get("expires_at"),
        "message": "Tokens refreshed successfully",
    }


@router.get("/health")
async def schwab_health() -> dict[str, object]:
    """
    Health check endpoint - verifies Schwab API connectivity.

    Tests:
    1. Token exists and is valid
    2. Can make API calls to Schwab

    Returns health status and SPX price if connected.
    """
    # Check if credentials configured
    if not SCHWAB_CLIENT_ID or not SCHWAB_CLIENT_SECRET:
        return {
            "status": "error",
            "authenticated": False,
            "api_connected": False,
            "message": "Schwab credentials not configured",
        }

    # Check if token exists
    token_file = load_tokens()
    if not token_file:
        return {
            "status": "error",
            "authenticated": False,
            "api_connected": False,
            "message": "No token found. Re-authentication required.",
        }

    # Check if token expired
    expires_at = token_file.get("expires_at")
    if expires_at:
        is_expired = datetime.now() > datetime.fromisoformat(expires_at)
        if is_expired:
            return {
                "status": "warning",
                "authenticated": True,
                "api_connected": False,
                "message": "Token expired. Will auto-refresh on next API call.",
            }

    # Try a simple API call to verify connectivity
    try:
        import requests

        access_token = get_access_token()
        if not access_token:
            return {
                "status": "error",
                "authenticated": False,
                "api_connected": False,
                "message": "Failed to get access token",
            }

        # Try to get SPX and futures quotes
        # Try continuous contract symbols /MES and /NQ (not /MNQ)
        response = requests.get(
            "https://api.schwabapi.com/marketdata/v1/quotes",
            params={"symbols": "$SPX,/MES,/NQ"},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=5,
        )

        if response.status_code == 200:
            data = response.json()
            spx_price = data.get("$SPX", {}).get("quote", {}).get("lastPrice")
            # Schwab returns futures under specific contract symbols (e.g., /MESH26)
            # Find keys that start with /MES and /NQ
            mes_key = next((k for k in data.keys() if k.startswith("/MES")), None)
            nq_key = next((k for k in data.keys() if k.startswith("/NQ")), None)
            mes_price = data.get(mes_key, {}).get("quote", {}).get("lastPrice") if mes_key else None
            mnq_price = data.get(nq_key, {}).get("quote", {}).get("lastPrice") if nq_key else None
            return {
                "status": "healthy",
                "authenticated": True,
                "api_connected": True,
                "spx_price": spx_price,
                "mes_price": mes_price,
                "mnq_price": mnq_price,
                "message": "Schwab API connected successfully",
            }
        else:
            return {
                "status": "error",
                "authenticated": True,
                "api_connected": False,
                "message": f"API call failed with status {response.status_code}",
            }

    except Exception as e:  # noqa: BLE001 - catch-all for API connection test
        return {
            "status": "error",
            "authenticated": True,
            "api_connected": False,
            "message": f"API connection test failed: {str(e)}",
        }


# =============================================================================
# Integration Helper
# =============================================================================


def get_schwab_headers() -> dict[str, str]:
    """
    Get headers for Schwab API requests.
    Use this in your SPX options streamer.
    """
    token = get_access_token()
    if not token:
        raise RuntimeError("No valid Schwab access token. Visit /schwab/login")
    return {"Authorization": f"Bearer {token}"}
