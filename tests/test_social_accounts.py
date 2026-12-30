"""
Backend tests for the Social Accounts API (/api/social) and the YouTube OAuth flow.
Google is never contacted: the three network calls of the flow are replaced per test.

Run from the project root:
    PYTHONPATH=. ./venv/bin/python -m unittest tests.test_social_accounts -v

The app resolves its database and storage from the current working directory, so the tests
run inside a temporary directory and never touch the real storage/ folder.
"""
import os
import sys
import shutil
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ORIGINAL_CWD = REPO_ROOT
_TMP = os.path.realpath(tempfile.mkdtemp(prefix="clipper_social_test_"))
os.chdir(_TMP)
sys.path.insert(0, REPO_ROOT)

from urllib.parse import urlparse, parse_qs  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from apps.api import main, social, social_youtube  # noqa: E402
from apps.api.database import SessionLocal, SocialAccount  # noqa: E402
from apps.api.social_tokens import decrypt_tokens  # noqa: E402

client = TestClient(main.app)

CREDENTIAL_ENV = [name for p in social.PLATFORMS for name in (p["client_id_env"], p["client_secret_env"])]


def tearDownModule():
    os.chdir(_ORIGINAL_CWD)
    shutil.rmtree(_TMP, ignore_errors=True)


SECRET = "super-secret-value-123"
YOUTUBE_ENV = {"YOUTUBE_CLIENT_ID": "client-id-abc", "YOUTUBE_CLIENT_SECRET": SECRET}
READONLY = "https://www.googleapis.com/auth/youtube.readonly"
UPLOAD = "https://www.googleapis.com/auth/youtube.upload"


def _without_credentials():
    return mock.patch.dict(os.environ, {name: "" for name in CREDENTIAL_ENV})


class SocialAccountsTests(unittest.TestCase):

    def test_four_platforms_start_not_connected(self):
        with _without_credentials():
            res = client.get("/api/social/accounts")
        self.assertEqual(res.status_code, 200, res.text)
        platforms = res.json()["platforms"]
        self.assertEqual([p["id"] for p in platforms], ["tiktok", "instagram", "threads", "youtube"])
        for p in platforms:
            self.assertEqual(p["status"], "not_connected")
            self.assertEqual(p["username"], "")
            self.assertEqual(p["granted_scopes"], [])
            self.assertFalse(p["can_publish"])
            self.assertFalse(p["can_connect"])
            self.assertFalse(p["app_configured"])
            self.assertEqual(len(p["missing_env"]), 2)
            self.assertTrue(p["prerequisites"])

    def test_credentials_alone_never_mean_connected_and_secret_is_not_returned(self):
        with _without_credentials(), mock.patch.dict(os.environ, YOUTUBE_ENV):
            res = client.get("/api/social/accounts")
        platforms = {p["id"]: p for p in res.json()["platforms"]}
        youtube = platforms["youtube"]
        self.assertTrue(youtube["app_configured"])
        self.assertTrue(youtube["can_connect"])
        self.assertEqual(youtube["status"], "not_connected")
        self.assertFalse(youtube["can_publish"])
        self.assertEqual(youtube["redirect_uri"], "http://localhost:3000/api/social/youtube/callback")
        self.assertNotIn(SECRET, res.text)
        # Platforms without an OAuth implementation can never be connected
        for name in ("tiktok", "instagram", "threads"):
            self.assertFalse(platforms[name]["integration_implemented"])
            self.assertFalse(platforms[name]["can_connect"])

    def test_other_origins_are_refused(self):
        self.assertEqual(client.get("/api/social/accounts", headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(client.get("/api/social/accounts", headers={"Origin": "http://localhost:3000"}).status_code, 200)
        self.assertEqual(client.get("/api/social/accounts", headers={"Origin": "http://127.0.0.1:3000"}).status_code, 200)

    def test_rest_of_the_api_is_unaffected_by_the_origin_check(self):
        self.assertEqual(client.get("/api/health", headers={"Origin": "https://evil.example"}).status_code, 200)


def _youtube_view():
    return next(p for p in client.get("/api/social/accounts").json()["platforms"] if p["id"] == "youtube")


def _fake_google(scopes, access="ACCESS-TOKEN-1", refresh="REFRESH-TOKEN-1", expires_in=3600, profile=None):
    """Stand-ins for the three calls the callback makes to Google."""
    profile = profile or {"account_id": "UC123", "username": "My Channel (@mychannel)"}
    return (
        mock.patch.object(social_youtube, "exchange_code", mock.AsyncMock(return_value={
            "access_token": access, "refresh_token": refresh, "expires_in": expires_in, "scopes": scopes})),
        mock.patch.object(social_youtube, "fetch_profile", mock.AsyncMock(return_value=profile)),
        mock.patch.object(social_youtube, "revoke", mock.AsyncMock(return_value=True)),
    )


class YouTubeOAuthTests(unittest.TestCase):

    def setUp(self):
        env = mock.patch.dict(os.environ, YOUTUBE_ENV)
        env.start()
        self.addCleanup(env.stop)
        social._pending.clear()
        db = SessionLocal()
        db.query(SocialAccount).delete()
        db.commit()
        db.close()

    def _start(self, permission="profile"):
        res = client.post("/api/social/youtube/connect", json={"permission": permission})
        self.assertEqual(res.status_code, 200, res.text)
        url = urlparse(res.json()["authorize_url"])
        return url, {k: v[0] for k, v in parse_qs(url.query).items()}

    def _callback(self, **params):
        res = client.get("/api/social/youtube/callback", params=params, follow_redirects=False)
        self.assertEqual(res.status_code, 302, res.text)
        location = urlparse(res.headers["location"])
        self.assertEqual(f"{location.scheme}://{location.netloc}{location.path}", "http://localhost:3000/social")
        return {k: v[0] for k, v in parse_qs(location.query).items()}

    def _connect(self, scopes, permission="profile", **google):
        _, query = self._start(permission)
        exchange, profile, revoke = _fake_google(scopes, **google)
        with exchange as exchange_mock, profile, revoke:
            result = self._callback(state=query["state"], code="auth-code")
        return result, exchange_mock

    def test_connect_opens_googles_consent_page_with_profile_scope_only(self):
        url, query = self._start()
        self.assertEqual(f"{url.scheme}://{url.netloc}{url.path}", "https://accounts.google.com/o/oauth2/v2/auth")
        self.assertEqual(query["client_id"], "client-id-abc")
        self.assertEqual(query["redirect_uri"], "http://localhost:3000/api/social/youtube/callback")
        self.assertEqual(query["response_type"], "code")
        self.assertEqual(query["scope"], READONLY)
        self.assertEqual(query["access_type"], "offline")
        self.assertEqual(query["code_challenge_method"], "S256")
        self.assertTrue(query["state"])
        self.assertNotIn(SECRET, url.query)

    def test_connect_needs_credentials_and_an_implemented_platform(self):
        with _without_credentials():
            self.assertEqual(client.post("/api/social/youtube/connect", json={}).status_code, 400)
        self.assertEqual(client.post("/api/social/tiktok/connect", json={}).status_code, 400)
        self.assertEqual(client.post("/api/social/myspace/connect", json={}).status_code, 404)
        self.assertEqual(
            client.post("/api/social/youtube/connect", json={}, headers={"Origin": "https://evil.example"}).status_code, 403)
        # Publish permission is a second step for an account that is already connected
        self.assertEqual(client.post("/api/social/youtube/connect", json={"permission": "publish"}).status_code, 400)

    def test_callback_rejects_unknown_reused_and_cross_platform_state(self):
        exchange, profile, revoke = _fake_google([READONLY])
        with exchange as exchange_mock, profile, revoke:
            self.assertEqual(self._callback(state="made-up", code="c")["error"], "invalid_state")
            self.assertEqual(self._callback(code="c")["error"], "invalid_state")
            _, query = self._start()
            social._pending[query["state"]]["expires"] = 0
            self.assertEqual(self._callback(state=query["state"], code="c")["error"], "invalid_state")
            exchange_mock.assert_not_called()
            _, query = self._start()
            self.assertEqual(self._callback(state=query["state"], code="c")["connected"], "1")
            self.assertEqual(self._callback(state=query["state"], code="c")["error"], "invalid_state")
            self.assertEqual(exchange_mock.call_count, 1)

    def test_declined_consent_connects_nothing(self):
        _, query = self._start()
        result = self._callback(state=query["state"], error="access_denied")
        self.assertEqual(result["error"], "access_denied")
        self.assertEqual(_youtube_view()["status"], "not_connected")

    def test_token_exchange_failure_connects_nothing(self):
        _, query = self._start()
        with mock.patch.object(social_youtube, "exchange_code",
                               mock.AsyncMock(side_effect=social_youtube.OAuthError("invalid_client"))):
            result = self._callback(state=query["state"], code="auth-code")
        self.assertEqual(result, {"platform": "youtube", "error": "token_exchange_failed", "detail": "invalid_client"})
        self.assertEqual(_youtube_view()["status"], "not_connected")

    def test_account_without_channel_or_profile_scope_is_not_connected(self):
        _, query = self._start()
        exchange, _, revoke = _fake_google([READONLY])
        no_channel = mock.patch.object(social_youtube, "fetch_profile",
                                       mock.AsyncMock(side_effect=social_youtube.OAuthError("no_channel")))
        with exchange, no_channel, revoke as revoke_mock:
            self.assertEqual(self._callback(state=query["state"], code="c")["error"], "no_channel")
            revoke_mock.assert_awaited_once()
        result, _ = self._connect([UPLOAD])
        self.assertEqual(result["error"], "missing_scope")
        self.assertEqual(_youtube_view()["status"], "not_connected")

    def test_successful_connect_stores_encrypted_tokens_and_exposes_none(self):
        result, exchange_mock = self._connect([READONLY])
        self.assertEqual(result, {"platform": "youtube", "connected": "1"})
        # PKCE: the verifier sent with the code matches the challenge sent to Google
        self.assertTrue(exchange_mock.await_args.args[4])

        res = client.get("/api/social/accounts")
        youtube = next(p for p in res.json()["platforms"] if p["id"] == "youtube")
        self.assertEqual(youtube["status"], "connected")
        self.assertEqual(youtube["username"], "My Channel (@mychannel)")
        self.assertEqual(youtube["granted_scopes"], [READONLY])
        self.assertFalse(youtube["can_publish"])
        for secret in ("ACCESS-TOKEN-1", "REFRESH-TOKEN-1", SECRET):
            self.assertNotIn(secret, res.text)

        db = SessionLocal()
        account = db.query(SocialAccount).filter(SocialAccount.platform == "youtube").first()
        blob = account.encrypted_tokens
        db.close()
        self.assertNotIn("ACCESS-TOKEN-1", blob)
        self.assertNotIn("REFRESH-TOKEN-1", blob)
        self.assertEqual(decrypt_tokens(blob), {"access_token": "ACCESS-TOKEN-1", "refresh_token": "REFRESH-TOKEN-1"})
        with open(os.path.join(_TMP, "storage", "ai_clipper.db"), "rb") as f:
            self.assertNotIn(b"REFRESH-TOKEN-1", f.read())

    def test_publish_permission_is_a_separate_step(self):
        self._connect([READONLY])
        _, query = self._start("publish")
        self.assertEqual(query["scope"].split(), [READONLY, UPLOAD])
        social._pending.clear()
        self._connect([READONLY, UPLOAD], permission="publish")
        self.assertTrue(_youtube_view()["can_publish"])
        # Asked for, but not ticked on the consent screen: connected, still no publish permission
        client.post("/api/social/youtube/disconnect")
        self._connect([READONLY])
        self._connect([READONLY], permission="publish")
        youtube = _youtube_view()
        self.assertEqual(youtube["status"], "connected")
        self.assertFalse(youtube["can_publish"])

    def test_expired_access_token_is_refreshed_and_revoked_login_becomes_expired(self):
        self._connect([READONLY], expires_in=0)
        fresh = {"access_token": "ACCESS-TOKEN-2", "refresh_token": "", "expires_in": 3600, "scopes": [READONLY]}
        with mock.patch.object(social_youtube, "refresh", mock.AsyncMock(return_value=fresh)) as refresh_mock:
            self.assertEqual(_youtube_view()["status"], "connected")
            self.assertEqual(_youtube_view()["status"], "connected")
            self.assertEqual(refresh_mock.await_count, 1)  # the second call used the fresh token
            self.assertEqual(refresh_mock.await_args.args[2], "REFRESH-TOKEN-1")

        db = SessionLocal()
        account = db.query(SocialAccount).filter(SocialAccount.platform == "youtube").first()
        self.assertEqual(decrypt_tokens(account.encrypted_tokens)["refresh_token"], "REFRESH-TOKEN-1")
        account.token_expires_at = None
        db.commit()
        db.close()
        with mock.patch.object(social_youtube, "refresh",
                               mock.AsyncMock(side_effect=social_youtube.OAuthError("invalid_grant"))):
            youtube = _youtube_view()
        self.assertEqual(youtube["status"], "expired")
        self.assertFalse(youtube["can_publish"])

    def test_disconnect_revokes_and_forgets_the_account(self):
        self._connect([READONLY])
        with mock.patch.object(social_youtube, "revoke", mock.AsyncMock(return_value=True)) as revoke_mock:
            res = client.post("/api/social/youtube/disconnect")
        self.assertEqual(res.json(), {"success": True, "platform": "youtube", "revoked": True})
        revoke_mock.assert_awaited_once_with("REFRESH-TOKEN-1")
        self.assertEqual(_youtube_view()["status"], "not_connected")
        self.assertEqual(client.post("/api/social/youtube/disconnect").status_code, 404)

    def test_tokens_and_secrets_are_never_logged(self):
        with self.assertLogs(level="DEBUG") as logs:
            self._connect([READONLY], expires_in=0)
            fresh = {"access_token": "ACCESS-TOKEN-2", "refresh_token": "", "expires_in": 3600, "scopes": [READONLY]}
            with mock.patch.object(social_youtube, "refresh", mock.AsyncMock(return_value=fresh)):
                _youtube_view()
            with mock.patch.object(social_youtube, "revoke", mock.AsyncMock(return_value=True)):
                client.post("/api/social/youtube/disconnect")
        output = "\n".join(logs.output)
        for secret in ("ACCESS-TOKEN-1", "ACCESS-TOKEN-2", "REFRESH-TOKEN-1", SECRET):
            self.assertNotIn(secret, output)


if __name__ == "__main__":
    unittest.main()
