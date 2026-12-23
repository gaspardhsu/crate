"""Tests for optional NAS access password lock, health endpoint, and iOS PWA assets."""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Iterator
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import auth
from app.database import get_db, init_db
from app.main import app, get_db_connection


class TestAuthLockAndPWA(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.db_path = self.tmp_path / "vinyl.db"
        init_db(self.db_path)
        auth._FAILED_ATTEMPTS.clear()

        def override_get_db() -> Iterator[sqlite3.Connection]:
            with get_db(self.db_path) as conn:
                yield conn

        app.dependency_overrides[get_db_connection] = override_get_db
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        auth._FAILED_ATTEMPTS.clear()
        self._tmpdir.cleanup()

    def test_auth_disabled_by_default_allows_all_endpoints(self) -> None:
        with patch.dict(os.environ, {"APP_ACCESS_PASSWORD": ""}, clear=False):
            status_res = self.client.get("/api/auth/status")
            self.assertEqual(status_res.status_code, 200)
            self.assertEqual(status_res.json(), {"enabled": False, "authenticated": True})

            records_res = self.client.get("/api/records")
            self.assertEqual(records_res.status_code, 200)

    def test_auth_enabled_protects_api_covers_and_docs_until_login(self) -> None:
        with patch.dict(os.environ, {"APP_ACCESS_PASSWORD": "vinyl-nas-secret"}, clear=False):
            # 1. Public shell, health, static CSS, PWA, and OAuth callback (state-protected) remain accessible
            self.assertEqual(self.client.get("/").status_code, 200)
            self.assertEqual(self.client.get("/api/health").status_code, 200)
            self.assertEqual(self.client.get("/static/app.css").status_code, 200)
            self.assertEqual(self.client.get("/manifest.webmanifest").status_code, 200)
            self.assertEqual(self.client.get("/apple-touch-icon.png").status_code, 200)
            # OAuth callback without valid state returns HTML error page (200), not 401 (with or without trailing slash)
            self.assertEqual(self.client.get("/api/gdrive/callback", params={"error": "access_denied"}).status_code, 200)
            self.assertTrue(auth.is_public_path("/api/gdrive/callback/"))

            st = self.client.get("/api/auth/status").json()
            self.assertEqual(st, {"enabled": True, "authenticated": False})

            # 2. Protected endpoints return 401 when unauthenticated
            self.assertEqual(self.client.get("/api/records").status_code, 401)
            self.assertEqual(self.client.get("/api/settings").status_code, 401)
            self.assertEqual(self.client.get("/docs").status_code, 401)
            self.assertEqual(self.client.get("/covers/nonexistent.jpg").status_code, 401)

            # 3. Wrong password returns 401
            bad_login = self.client.post("/api/auth/login", json={"password": "wrong-password"})
            self.assertEqual(bad_login.status_code, 401)
            self.assertEqual(self.client.get("/api/records").status_code, 401)

            # 4. Correct password sets HttpOnly session cookie and unlocks API
            ok_login = self.client.post("/api/auth/login", json={"password": "vinyl-nas-secret"})
            self.assertEqual(ok_login.status_code, 200)
            self.assertEqual(ok_login.json(), {"enabled": True, "authenticated": True})
            self.assertIn(auth.AUTH_COOKIE_NAME, ok_login.cookies)

            self.assertEqual(self.client.get("/api/auth/status").json(), {"enabled": True, "authenticated": True})
            self.assertEqual(self.client.get("/api/records").status_code, 200)
            self.assertEqual(self.client.get("/docs").status_code, 200)

            # 5. Logout clears session cookie and re-locks API
            out_res = self.client.post("/api/auth/logout")
            self.assertEqual(out_res.status_code, 200)
            self.assertEqual(out_res.json(), {"enabled": True, "authenticated": False})
            self.assertEqual(self.client.get("/api/records").status_code, 401)

    def test_auth_rate_limiting_blocks_brute_force(self) -> None:
        with patch.dict(os.environ, {"APP_ACCESS_PASSWORD": "correct-pass"}, clear=False):
            for _ in range(auth.MAX_FAILED_ATTEMPTS):
                res = self.client.post("/api/auth/login", json={"password": "bad"})
                self.assertEqual(res.status_code, 401)

            blocked = self.client.post("/api/auth/login", json={"password": "correct-pass"})
            self.assertEqual(blocked.status_code, 429)

    def test_pwa_manifest_and_ios_meta_tags(self) -> None:
        manifest_res = self.client.get("/manifest.webmanifest")
        self.assertEqual(manifest_res.status_code, 200)
        manifest = manifest_res.json()
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["name"], "Crate")
        self.assertGreaterEqual(len(manifest["icons"]), 2)

        icon_res = self.client.get("/apple-touch-icon.png")
        self.assertEqual(icon_res.status_code, 200)
        self.assertEqual(icon_res.headers["content-type"], "image/png")

        index_html = self.client.get("/").text
        self.assertIn('rel="manifest" href="/manifest.webmanifest"', index_html)
        self.assertIn('rel="apple-touch-icon"', index_html)
        self.assertIn("viewport-fit=cover", index_html)
        self.assertIn('name="apple-mobile-web-app-capable" content="yes"', index_html)


if __name__ == "__main__":
    unittest.main()
