"""
YouTube (Google) OAuth 2.0 for the Social Accounts feature: authorization code flow with PKCE.

Profile and publish permission are separate scopes. Connecting asks only for read access to the
channel (its name); upload permission is requested in its own consent step.
Tokens are sent in request bodies or the Authorization header, never in a URL, so they cannot
end up in request logs.
"""
from typing import Any, Dict, List
from urllib.parse import urlencode

import httpx

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"

PROFILE_SCOPES = ["https://www.googleapis.com/auth/youtube.readonly"]
PUBLISH_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

TIMEOUT = 20.0


class OAuthError(RuntimeError):
    """A failed OAuth step. `code` is the provider's short error code; it never contains a token."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def authorize_url(client_id: str, redirect_uri: str, state: str, code_challenge: str, scopes: List[str]) -> str:
    return AUTHORIZE_URL + "?" + urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "access_type": "offline",           # ask for a refresh token
        "include_granted_scopes": "true",   # keep permissions granted in an earlier step
        "prompt": "consent",                # always show the consent screen, so a refresh token is returned
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    })


def _token_result(res: httpx.Response) -> Dict[str, Any]:
    try:
        data = res.json()
    except ValueError:
        data = {}
    if res.status_code != 200 or not isinstance(data, dict) or not data.get("access_token"):
        code = str(data.get("error") or f"http_{res.status_code}") if isinstance(data, dict) else f"http_{res.status_code}"
        description = str(data.get("error_description") or "") if isinstance(data, dict) else ""
        raise OAuthError(code, description)
    return {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or "",
        "expires_in": int(data.get("expires_in") or 0),
        "scopes": str(data.get("scope") or "").split(),
    }


async def exchange_code(client_id: str, client_secret: str, redirect_uri: str, code: str, code_verifier: str) -> Dict[str, Any]:
    async with httpx.AsyncClient(timeout=TIMEOUT) as http:
        res = await http.post(TOKEN_URL, data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        })
    return _token_result(res)


async def refresh(client_id: str, client_secret: str, refresh_token: str) -> Dict[str, Any]:
    """New access token. Raises OAuthError("invalid_grant") when the user must log in again."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as http:
        res = await http.post(TOKEN_URL, data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
        })
    return _token_result(res)


async def fetch_profile(access_token: str) -> Dict[str, str]:
    """The YouTube channel of the logged-in Google account."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as http:
        res = await http.get(
            CHANNELS_URL,
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
    if res.status_code != 200:
        try:
            reason = res.json()["error"]["errors"][0]["reason"]
        except Exception:
            reason = f"http_{res.status_code}"
        raise OAuthError(str(reason), "YouTube did not return the channel.")
    items = res.json().get("items") or []
    if not items:
        raise OAuthError("no_channel", "This Google account has no YouTube channel.")
    snippet = items[0].get("snippet") or {}
    title = str(snippet.get("title") or "")
    handle = str(snippet.get("customUrl") or "")
    return {
        "account_id": str(items[0].get("id") or ""),
        "username": f"{title} ({handle})" if title and handle else (title or handle),
    }


async def revoke(token: str) -> bool:
    """Withdraw the app's access at Google. True only when Google confirmed it."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as http:
        res = await http.post(REVOKE_URL, data={"token": token})
    return res.status_code == 200
