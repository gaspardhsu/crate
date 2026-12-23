"""Tests for Stage A: unified paths, PKCE Desktop OAuth, reverse-proxy URI, and offline CSS."""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Iterator
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app import gdrive, paths
from app.database import get_db, init_db
from app.main import app, get_db_connection


class _MockRes:
    def __init__(self, status_code: int = 200, json_data: Any = None) -> None:
        self.status_code = status_code
        self._json = json_data
        self.text = ""

    def json(self) -> Any:
        return self._json


class _CaptureHttpx:
    def __init__(self, capture: dict[str, Any], *args, **kwargs) -> None:
        self._capture = capture

    def __enter__(self) -> "_CaptureHttpx":
        return self

    def __exit__(self, *args) -> None:
        return None

    def post(self, url: str, **kwargs) -> _MockRes:
        self._capture["token_post_data"] = kwargs.get("data")
        return _MockRes(
            200,
            {"access_token": "tok_pkce", "refresh_token": "ref_pkce", "expires_in": 3600},
        )

    def get(self, url: str, **kwargs) -> _MockRes:
        return _MockRes(200, {"user": {"emailAddress": "desktop@example.com"}})


class TestStageADesktopReadiness(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.db_path = self.tmp_path / "vinyl.db"
        self.token_path = self.tmp_path / "gdrive_token.json"
        init_db(self.db_path)
        gdrive._PENDING_OAUTH_STATES.clear()

        def override_get_db() -> Iterator[sqlite3.Connection]:
            with get_db(self.db_path) as conn:
                yield conn

        app.dependency_overrides[get_db_connection] = override_get_db
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        gdrive._PENDING_OAUTH_STATES.clear()
        self._tmpdir.cleanup()

    def test_unified_path_resolution_modes(self) -> None:
        fake_home = self.tmp_path / "home"
        fake_home.mkdir()

        # 1. Dev mode -> repo root
        dev_root = paths.get_user_data_root(env={}, is_frozen=False, home_dir=fake_home)
        self.assertEqual(dev_root, paths.BASE_DIR)

        # 2. Frozen macOS -> ~/Library/Application Support/Crate
        mac_root = paths.get_user_data_root(
            env={}, is_frozen=True, platform_name="darwin", home_dir=fake_home
        )
        self.assertEqual(mac_root, (fake_home / "Library" / "Application Support" / "Crate").resolve())

        # 3. Frozen Windows -> %APPDATA%/Crate
        win_appdata = self.tmp_path / "WinAppData"
        win_root = paths.get_user_data_root(
            env={"APPDATA": str(win_appdata)},
            is_frozen=True,
            platform_name="win32",
            home_dir=fake_home,
        )
        self.assertEqual(win_root, (win_appdata / "Crate").resolve())

        # 4. Explicit VINYL_DATA_DIR override wins over frozen & dev
        nas_dir = self.tmp_path / "nas_mount"
        nas_root = paths.get_user_data_root(
            env={"VINYL_DATA_DIR": str(nas_dir)},
            is_frozen=True,
            platform_name="darwin",
            home_dir=fake_home,
        )
        self.assertEqual(nas_root, nas_dir.resolve())

        # 5. Bundle root in frozen mode resolves _MEIPASS
        fake_meipass = self.tmp_path / "bundle_res"
        fake_meipass.mkdir()
        self.assertEqual(
            paths.get_bundle_root(is_frozen=True, meipass=str(fake_meipass)),
            fake_meipass.resolve(),
        )

    def test_pkce_s256_builtin_desktop_client_and_proxy_redirect_uri(self) -> None:
        capture: dict[str, Any] = {}
        with patch("app.gdrive.TOKEN_FILE_PATH", self.token_path), patch(
            "app.gdrive.BUILTIN_GOOGLE_CLIENT_ID", "builtin-desktop-client.apps.googleusercontent.com"
        ), patch("app.gdrive.BUILTIN_GOOGLE_CLIENT_SECRET", ""), patch.dict(
            os.environ, {"GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": ""}, clear=False
        ), patch("app.gdrive.load_dotenv"), patch(
            "app.gdrive.httpx.Client",
            side_effect=lambda *a, **kw: _CaptureHttpx(capture, *a, **kw),
        ):
            # Reverse-proxy headers produce HTTPS redirect URI automatically
            st = self.client.get(
                "/api/gdrive/status",
                headers={
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-Host": "myvinyl.synology.me:8443",
                },
            ).json()
            self.assertTrue(st["has_credentials"])
            self.assertEqual(st["credentials_source"], "builtin")
            self.assertEqual(
                st["redirect_uri"],
                "https://myvinyl.synology.me:8443/api/gdrive/callback",
            )

            # Generate PKCE auth URL using built-in Desktop client ID (no client_secret needed)
            auth_res = self.client.post("/api/gdrive/auth-url", json={})
            self.assertEqual(auth_res.status_code, 200)
            qs = parse_qs(urlparse(auth_res.json()["auth_url"]).query)
            self.assertEqual(qs["code_challenge_method"], ["S256"])
            challenge = qs["code_challenge"][0]
            state_token = qs["state"][0]

            # Complete callback and verify SHA256(code_verifier) == code_challenge
            cb = self.client.get("/api/gdrive/callback", params={"code": "pkce_code", "state": state_token})
            self.assertEqual(cb.status_code, 200)
            self.assertIn('"ok": true', cb.text)

            posted = capture["token_post_data"]
            verifier = posted["code_verifier"]
            expected_challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
                .rstrip(b"=")
                .decode("ascii")
            )
            self.assertEqual(expected_challenge, challenge)
            self.assertNotIn("client_secret", posted)

    def test_offline_static_css_served_without_cdn(self) -> None:
        css_res = self.client.get("/static/app.css")
        self.assertEqual(css_res.status_code, 200)
        self.assertIn("text/css", css_res.headers["content-type"])
        self.assertIn(".bg-ink", css_res.text)

        index_res = self.client.get("/")
        self.assertEqual(index_res.status_code, 200)
        self.assertIn("/static/app.css", index_res.text)
        self.assertNotIn("cdn.tailwindcss.com", index_res.text)


if __name__ == "__main__":
    unittest.main()
