"""
Social Accounts: connect TikTok, Instagram, Threads and YouTube through their official OAuth.

Only platforms listed in OAUTH_PROVIDERS can really be connected; the others report what is
still missing. An account counts as connected only after the platform returned tokens and the
account's profile. Client secrets and tokens never leave the backend and are never logged;
tokens are stored encrypted (see social_tokens.py). Connecting an account never publishes anything.
"""
import os
import re
import json
import time
import base64
import hashlib
import logging
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from apps.api.database import get_db, SocialAccount
from apps.api.social_tokens import encrypt_tokens, decrypt_tokens, TokenStoreError
from apps.api import social_youtube
from apps.api.social_youtube import OAuthError

logger = logging.getLogger(__name__)

# Web origins allowed to call the social API. A request made by a page on any other site
# carries that site's Origin header and is refused.
DEFAULT_ALLOWED_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000"

# Where the browser reaches AI Clipper. The OAuth redirect URI registered at each platform is
# built from it, and the user is sent back to it after the consent screen.
DEFAULT_REDIRECT_BASE = "http://localhost:3000"

# OAuth flows that are implemented and can really connect an account. A platform outside this
# map is never offered a working Connect button.
OAUTH_PROVIDERS: Dict[str, Any] = {"youtube": social_youtube}

# Login attempts waiting for their callback: state -> {platform, code_verifier, scopes, expires}.
# Kept in memory only (single worker); a backend restart simply means clicking Connect again.
STATE_TTL_SECONDS = 600
_pending: Dict[str, Dict[str, Any]] = {}

PLATFORMS: List[Dict[str, Any]] = [
    {
        "id": "tiktok",
        "name": "TikTok",
        "api": "Content Posting API",
        "client_id_env": "TIKTOK_CLIENT_KEY",
        "client_secret_env": "TIKTOK_CLIENT_SECRET",
        "publish_scopes": ["video.publish"],
        "prerequisites": [
            "Create an app at developers.tiktok.com and add Login Kit and the Content Posting API.",
            "Enable Direct Post for the Content Posting API and request the video.publish scope.",
            "Register the local callback URL as a Login Kit redirect URI.",
            "Until the app passes TikTok's audit, every post it makes is forced to private.",
        ],
        "docs_url": "https://developers.tiktok.com/doc/content-posting-api-get-started",
    },
    {
        "id": "instagram",
        "name": "Instagram",
        "api": "Instagram API with Instagram Login",
        "client_id_env": "INSTAGRAM_APP_ID",
        "client_secret_env": "INSTAGRAM_APP_SECRET",
        "publish_scopes": ["instagram_business_basic", "instagram_business_content_publish"],
        "prerequisites": [
            "The Instagram account must be a professional account (Business or Creator).",
            "Create a Meta app with the Instagram product and Business Login configured.",
            "Add the callback URL to the app's valid OAuth redirect URIs.",
            "Reels are published from a public video URL: a local file cannot be uploaded directly.",
        ],
        "docs_url": "https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/content-publishing",
    },
    {
        "id": "threads",
        "name": "Threads",
        "api": "Threads API",
        "client_id_env": "THREADS_APP_ID",
        "client_secret_env": "THREADS_APP_SECRET",
        "publish_scopes": ["threads_basic", "threads_content_publish"],
        "prerequisites": [
            "Create a Meta app with the Threads use case.",
            "Add the callback URL to the app's valid OAuth redirect URIs.",
            "Videos are published from a public video URL: a local file cannot be uploaded directly.",
            "Post text is limited to 500 characters.",
        ],
        "docs_url": "https://developers.facebook.com/docs/threads/posts",
    },
    {
        "id": "youtube",
        "name": "YouTube",
        "api": "YouTube Data API v3",
        "client_id_env": "YOUTUBE_CLIENT_ID",
        "client_secret_env": "YOUTUBE_CLIENT_SECRET",
        "publish_scopes": ["https://www.googleapis.com/auth/youtube.upload"],
        "prerequisites": [
            "Create a Google Cloud project and enable the YouTube Data API v3.",
            "Configure the OAuth consent screen and add your Google account as a test user.",
            "Create an OAuth client of type Web application and register the redirect URI shown below.",
            "The Google account must own a YouTube channel.",
        ],
        "docs_url": "https://developers.google.com/youtube/v3/guides/uploading_a_video",
    },
]


def require_local_origin(request: Request):
    """Refuse calls made by a web page that is not the AI Clipper frontend."""
    origin = request.headers.get("origin")
    if not origin:
        return  # same-origin GET, direct navigation, or a non-browser client on this machine
    allowed = {o.strip().rstrip("/") for o in os.getenv("SOCIAL_ALLOWED_ORIGINS", DEFAULT_ALLOWED_ORIGINS).split(",")}
    if origin.rstrip("/") not in allowed:
        raise HTTPException(status_code=403, detail="This origin is not allowed to use the social API.")


router = APIRouter(prefix="/api/social", dependencies=[Depends(require_local_origin)])

PLATFORMS_BY_ID = {p["id"]: p for p in PLATFORMS}


def _redirect_base() -> str:
    return os.getenv("SOCIAL_REDIRECT_BASE", DEFAULT_REDIRECT_BASE).strip().rstrip("/")


def _redirect_uri(platform_id: str) -> str:
    return f"{_redirect_base()}/api/social/{platform_id}/callback"


def _missing_env(platform: Dict[str, Any]) -> List[str]:
    return [
        name for name in (platform["client_id_env"], platform["client_secret_env"])
        if not os.getenv(name, "").strip()
    ]


def _credentials(platform: Dict[str, Any]):
    return os.getenv(platform["client_id_env"], "").strip(), os.getenv(platform["client_secret_env"], "").strip()


def _granted_scopes(account: Optional[SocialAccount]) -> List[str]:
    try:
        return list(json.loads(account.granted_scopes_json or "[]")) if account else []
    except ValueError:
        return []


def _mark_expired(db: Session, account: SocialAccount):
    account.status = "expired"
    db.commit()


async def valid_access_token(db: Session, platform: Dict[str, Any], account: Optional[SocialAccount]) -> Optional[str]:
    """
    A usable access token of a connected account, refreshed when it ran out. Returns None when
    there is none; the account is marked expired when only a new login can fix that.
    """
    provider = OAUTH_PROVIDERS.get(platform["id"])
    if not provider or not account or account.status != "connected":
        return None
    try:
        tokens = decrypt_tokens(account.encrypted_tokens or "")
    except TokenStoreError as e:
        logger.warning(f"{platform['name']} account needs a new login: {e}")
        _mark_expired(db, account)
        return None
    if account.token_expires_at and account.token_expires_at - datetime.utcnow() > timedelta(seconds=60):
        return tokens.get("access_token")
    if not tokens.get("refresh_token"):
        _mark_expired(db, account)
        return None
    client_id, client_secret = _credentials(platform)
    if not client_id or not client_secret:
        return None
    try:
        fresh = await provider.refresh(client_id, client_secret, tokens["refresh_token"])
    except OAuthError as e:
        logger.warning(f"{platform['name']} token refresh was refused ({e.code}).")
        if e.code == "invalid_grant":  # revoked or expired at the platform: only a new login helps
            _mark_expired(db, account)
        return None
    except httpx.HTTPError as e:
        logger.warning(f"{platform['name']} token refresh could not reach the platform ({type(e).__name__}).")
        return None
    tokens["access_token"] = fresh["access_token"]
    if fresh["refresh_token"]:
        tokens["refresh_token"] = fresh["refresh_token"]
    account.encrypted_tokens = encrypt_tokens(tokens)
    account.token_expires_at = datetime.utcnow() + timedelta(seconds=fresh["expires_in"])
    db.commit()
    return tokens["access_token"]


def _platform_view(platform: Dict[str, Any], account: Optional[SocialAccount]) -> Dict[str, Any]:
    missing_env = _missing_env(platform)
    provider = OAUTH_PROVIDERS.get(platform["id"])
    implemented = provider is not None
    # An account only counts as connected when a completed OAuth flow stored it
    connected = bool(account and account.status in ("connected", "expired"))
    granted = _granted_scopes(account) if connected else []

    if not implemented:
        blocked_reason = "This integration is not implemented yet. Connecting is not possible."
    elif missing_env:
        blocked_reason = "Developer app credentials are missing: " + ", ".join(missing_env)
    else:
        blocked_reason = ""

    return {
        "id": platform["id"],
        "name": platform["name"],
        "api": platform["api"],
        "status": account.status if connected else "not_connected",
        "username": (account.username or "") if connected else "",
        "integration_implemented": implemented,
        "app_configured": not missing_env,
        "missing_env": missing_env,
        "can_connect": implemented and not missing_env,
        "blocked_reason": blocked_reason,
        "redirect_uri": _redirect_uri(platform["id"]) if implemented else "",
        "profile_scopes": list(provider.PROFILE_SCOPES) if implemented else [],
        "publish_scopes": platform["publish_scopes"],
        "granted_scopes": granted,
        "can_publish": connected and account.status == "connected"
        and all(scope in granted for scope in platform["publish_scopes"]),
        "prerequisites": platform["prerequisites"],
        "docs_url": platform["docs_url"],
    }


@router.get("/accounts")
async def list_social_accounts(db: Session = Depends(get_db)):
    """Connection status of every supported platform. Never returns secrets or tokens."""
    accounts = {a.platform: a for a in db.query(SocialAccount).all()}
    views = []
    for platform in PLATFORMS:
        account = accounts.get(platform["id"])
        # Finds out now whether the login is still valid, so "Connected" is never stale
        await valid_access_token(db, platform, account)
        views.append(_platform_view(platform, account))
    return {"platforms": views}


def _connectable(platform_id: str):
    platform = PLATFORMS_BY_ID.get(platform_id)
    if not platform:
        raise HTTPException(status_code=404, detail="Unknown platform.")
    provider = OAUTH_PROVIDERS.get(platform_id)
    if not provider:
        raise HTTPException(status_code=400, detail=f"The {platform['name']} integration is not implemented yet.")
    missing = _missing_env(platform)
    if missing:
        raise HTTPException(status_code=400, detail="Developer app credentials are missing in .env: " + ", ".join(missing))
    return platform, provider


@router.post("/{platform_id}/connect")
def start_connect(platform_id: str, payload: dict = {}, db: Session = Depends(get_db)):
    """
    Start the platform's official OAuth login and return its URL for the browser to open.
    {"permission": "profile"} connects the account; {"permission": "publish"} asks for the
    publish permission of an account that is already connected.
    """
    platform, provider = _connectable(platform_id)
    permission = payload.get("permission", "profile")
    if permission not in ("profile", "publish"):
        raise HTTPException(status_code=400, detail="permission must be 'profile' or 'publish'.")
    account = db.query(SocialAccount).filter(SocialAccount.platform == platform_id).first()
    if permission == "publish" and not (account and account.status == "connected"):
        raise HTTPException(status_code=400, detail="Connect the account first, then grant the publish permission.")

    scopes = list(provider.PROFILE_SCOPES)
    # A reconnect keeps the publish permission that was granted before
    had_publish = all(s in _granted_scopes(account) for s in provider.PUBLISH_SCOPES)
    if permission == "publish" or had_publish:
        scopes += list(provider.PUBLISH_SCOPES)

    now = time.time()
    for key in [k for k, v in _pending.items() if v["expires"] < now]:
        _pending.pop(key, None)
    state = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
    _pending[state] = {
        "platform": platform_id,
        "code_verifier": code_verifier,
        "scopes": scopes,
        "expires": now + STATE_TTL_SECONDS,
    }
    client_id, _ = _credentials(platform)
    return {"authorize_url": provider.authorize_url(client_id, _redirect_uri(platform_id), state, code_challenge, scopes)}


def _back_to_app(platform_id: str, **params: str) -> RedirectResponse:
    return RedirectResponse(f"{_redirect_base()}/social?" + urlencode({"platform": platform_id, **params}), status_code=302)


def _error_detail(value: Any) -> str:
    """A provider error code that is safe to put in a URL and show (short, letters/digits/_ only)."""
    return re.sub(r"[^a-z0-9_]", "", str(value or "").lower())[:40]


@router.get("/{platform_id}/callback")
async def oauth_callback(
    platform_id: str,
    state: str = "",
    code: str = "",
    error: str = "",
    db: Session = Depends(get_db),
):
    """Where the platform sends the browser after the consent screen. Always ends on /social."""
    if platform_id not in PLATFORMS_BY_ID or platform_id not in OAUTH_PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown platform.")
    platform, provider = PLATFORMS_BY_ID[platform_id], OAUTH_PROVIDERS[platform_id]

    # The state must be one this backend issued, for this platform, still valid, and unused
    pending = _pending.pop(state, None) if state else None
    if not pending or pending["platform"] != platform_id or pending["expires"] < time.time():
        return _back_to_app(platform_id, error="invalid_state")
    if error:
        return _back_to_app(
            platform_id, error="access_denied" if error == "access_denied" else "provider_error", detail=_error_detail(error)
        )
    if not code:
        return _back_to_app(platform_id, error="provider_error", detail="missing_code")
    client_id, client_secret = _credentials(platform)
    if not client_id or not client_secret:
        return _back_to_app(platform_id, error="not_configured")

    try:
        tokens = await provider.exchange_code(
            client_id, client_secret, _redirect_uri(platform_id), code, pending["code_verifier"]
        )
    except OAuthError as e:
        logger.warning(f"{platform['name']} refused the authorization code ({e.code}).")
        return _back_to_app(platform_id, error="token_exchange_failed", detail=_error_detail(e.code))
    except httpx.HTTPError as e:
        logger.warning(f"{platform['name']} token exchange could not reach the platform ({type(e).__name__}).")
        return _back_to_app(platform_id, error="network_error")

    # Trust only the scopes the platform says were granted, not the ones that were asked for
    granted = tokens["scopes"]
    try:
        if not all(scope in granted for scope in provider.PROFILE_SCOPES):
            raise OAuthError("missing_scope")
        profile = await provider.fetch_profile(tokens["access_token"])
    except (OAuthError, httpx.HTTPError) as e:
        code_name = e.code if isinstance(e, OAuthError) else "network_error"
        logger.warning(f"{platform['name']} account could not be connected ({code_name}).")
        try:
            await provider.revoke(tokens["refresh_token"] or tokens["access_token"])  # nothing is kept
        except httpx.HTTPError:
            pass
        known = code_name in ("missing_scope", "no_channel", "network_error")
        return _back_to_app(
            platform_id, error=code_name if known else "profile_failed", detail="" if known else _error_detail(code_name)
        )

    account = db.query(SocialAccount).filter(SocialAccount.platform == platform_id).first()
    stored = {"access_token": tokens["access_token"], "refresh_token": tokens["refresh_token"]}
    if not stored["refresh_token"] and account and account.account_id == profile["account_id"]:
        try:
            stored["refresh_token"] = decrypt_tokens(account.encrypted_tokens or "").get("refresh_token", "")
        except TokenStoreError:
            pass
    if not account:
        account = SocialAccount(platform=platform_id)
        db.add(account)
    account.status = "connected"
    account.account_id = profile["account_id"]
    account.username = profile["username"]
    account.granted_scopes_json = json.dumps(granted)
    account.encrypted_tokens = encrypt_tokens(stored)
    account.token_expires_at = datetime.utcnow() + timedelta(seconds=tokens["expires_in"])
    account.connected_at = datetime.utcnow()
    db.commit()
    logger.info(f"{platform['name']} account connected.")
    return _back_to_app(platform_id, connected="1")


@router.post("/{platform_id}/disconnect")
async def disconnect(platform_id: str, db: Session = Depends(get_db)):
    """
    Forget the account: its tokens are deleted here and the app's access is withdrawn at the
    platform. "revoked" is false when the platform could not confirm that.
    """
    platform = PLATFORMS_BY_ID.get(platform_id)
    provider = OAUTH_PROVIDERS.get(platform_id)
    account = db.query(SocialAccount).filter(SocialAccount.platform == platform_id).first()
    if not platform or not provider or not account:
        raise HTTPException(status_code=404, detail="No connected account for this platform.")
    revoked = False
    try:
        tokens = decrypt_tokens(account.encrypted_tokens or "")
        token = tokens.get("refresh_token") or tokens.get("access_token")
        if token:
            revoked = await provider.revoke(token)
    except (TokenStoreError, httpx.HTTPError) as e:
        logger.warning(f"{platform['name']} access could not be revoked at the platform ({type(e).__name__}).")
    db.delete(account)
    db.commit()
    logger.info(f"{platform['name']} account disconnected (revoked at platform: {revoked}).")
    return {"success": True, "platform": platform_id, "revoked": revoked}
