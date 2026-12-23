"""Tests for Google Drive OAuth binding, cloud backup upload, listing, and restore."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from typing import Any, Iterator
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
import zipfile

from fastapi.testclient import TestClient

from app import gdrive
from app.database import get_db, init_db
from app.main import app, get_db_connection


class _MockResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: Any = None,
        content: bytes = b"",
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.content = content
        self.text = text or (json.dumps(json_data) if json_data is not None else "")

    def json(self) -> Any:
        if self._json_data is None:
            raise ValueError("No JSON payload")
        return self._json_data


class _MockHttpxClient:
    """In-memory mock for httpx.Client routing Google OAuth & Drive v3 calls."""

    def __init__(self, handler, *args, **kwargs) -> None:
        self._handler = handler

    def __enter__(self) -> "_MockHttpxClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def get(self, url: str, **kwargs) -> _MockResponse:
        return self._handler("GET", url, kwargs)

    def post(self, url: str, **kwargs) -> _MockResponse:
        return self._handler("POST", url, kwargs)


class TestGoogleDriveBackup(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.db_path = self.tmp_path / "vinyl.db"
        self.covers_dir = self.tmp_path / "covers"
        self.covers_dir.mkdir(parents=True, exist_ok=True)
        (self.covers_dir / ".gitkeep").write_text("", encoding="utf-8")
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

    def _seed_sample_record(self) -> int:
        res = self.client.post(
            "/api/records",
            json={
                "artist": "Ryuichi Sakamoto",
                "title": "Thousand Knives",
                "year": 1978,
                "location": "A-1",
                "tracks": [{"disc_no": 1, "position": "A1", "title": "Thousand Knives", "duration": "9:35"}],
            },
        )
        self.assertEqual(res.status_code, 201)
        record_id = res.json()["id"]
        (self.covers_dir / f"{record_id}.jpg").write_bytes(b"\xff\xd8\xff\xe0MOCKCOVERDATA")
        with get_db(self.db_path) as conn:
            conn.execute(
                "UPDATE records SET cover_path = ? WHERE id = ?",
                (f"/covers/{record_id}.jpg", record_id),
            )
            conn.commit()
        return record_id

    def test_oauth_flow_bind_and_disconnect(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> _MockResponse:
            if url == gdrive.GOOGLE_TOKEN_URL:
                return _MockResponse(
                    200,
                    json_data={
                        "access_token": "mock_access_123",
                        "refresh_token": "mock_refresh_456",
                        "expires_in": 3600,
                    },
                )
            if url == f"{gdrive.DRIVE_API_BASE}/about":
                return _MockResponse(
                    200,
                    json_data={
                        "user": {
                            "emailAddress": "collector@example.com",
                            "displayName": "Vinyl Collector",
                        }
                    },
                )
            if url == gdrive.GOOGLE_REVOKE_URL:
                return _MockResponse(200)
            raise AssertionError(f"Unexpected HTTP call: {method} {url}")

        with patch("app.gdrive.TOKEN_FILE_PATH", self.token_path), patch(
            "app.gdrive.BUILTIN_GOOGLE_CLIENT_ID", ""
        ), patch("app.gdrive.BUILTIN_GOOGLE_CLIENT_SECRET", ""), patch.dict(
            os.environ, {"GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": ""}, clear=False
        ), patch("app.gdrive.load_dotenv"), patch(
            "app.gdrive.httpx.Client",
            side_effect=lambda *a, **kw: _MockHttpxClient(handler, *a, **kw),
        ):
            # 1. Initially unbound & no credentials
            status_res = self.client.get("/api/gdrive/status")
            self.assertEqual(status_res.status_code, 200)
            status_body = status_res.json()
            self.assertFalse(status_body["connected"])
            self.assertFalse(status_body["has_credentials"])

            # 2. Missing credentials rejected
            bad_auth = self.client.post("/api/gdrive/auth-url", json={})
            self.assertEqual(bad_auth.status_code, 400)

            # 3. Valid credentials produce OAuth URL
            auth_res = self.client.post(
                "/api/gdrive/auth-url",
                json={
                    "client_id": "1234567890-abcdefg.apps.googleusercontent.com",
                    "client_secret": "GOCSPX-secret-value",
                },
            )
            self.assertEqual(auth_res.status_code, 200)
            auth_url = auth_res.json()["auth_url"]
            parsed = urlparse(auth_url)
            qs = parse_qs(parsed.query)
            self.assertEqual(qs["scope"], [gdrive.DRIVE_SCOPE])
            self.assertEqual(qs["access_type"], ["offline"])
            state_token = qs["state"][0]

            # Token file permissions must be 0o600
            mode = self.token_path.stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

            # 4. Invalid state returns failure HTML
            bad_cb = self.client.get("/api/gdrive/callback", params={"code": "abc", "state": "invalid"})
            self.assertEqual(bad_cb.status_code, 200)
            self.assertIn('"ok": false', bad_cb.text)

            # 5. Valid callback exchanges code and binds account
            ok_cb = self.client.get("/api/gdrive/callback", params={"code": "auth_code_1", "state": state_token})
            self.assertEqual(ok_cb.status_code, 200)
            self.assertIn('"ok": true', ok_cb.text)
            self.assertIn("collector@example.com", ok_cb.text)

            # 6. Status now reports connected and never leaks secrets
            bound_status = self.client.get("/api/gdrive/status").json()
            self.assertTrue(bound_status["connected"])
            self.assertEqual(bound_status["account_email"], "collector@example.com")
            self.assertNotIn("GOCSPX-secret-value", json.dumps(bound_status))
            self.assertNotIn("mock_refresh_456", json.dumps(bound_status))

            # 7. Disconnect clears tokens but retains credentials by default
            disc_res = self.client.post("/api/gdrive/disconnect")
            self.assertEqual(disc_res.status_code, 200)
            disc_body = disc_res.json()
            self.assertFalse(disc_body["connected"])
            self.assertTrue(disc_body["has_credentials"])
            self.assertIsNone(disc_body["account_email"])

            # 8. Re-saving the same client_id with empty secret preserves existing client_secret
            save_same = self.client.post(
                "/api/gdrive/credentials",
                json={"client_id": "1234567890-abcdefg.apps.googleusercontent.com"},
            )
            self.assertEqual(save_same.status_code, 200)
            saved_id, saved_secret, _ = gdrive.get_oauth_credentials(self.token_path)
            self.assertEqual(saved_id, "1234567890-abcdefg.apps.googleusercontent.com")
            self.assertEqual(saved_secret, "GOCSPX-secret-value")

            # Switching to a different client_id without a secret clears the old secret
            save_diff = self.client.post(
                "/api/gdrive/credentials",
                json={"client_id": "9999999999-other.apps.googleusercontent.com"},
            )
            self.assertEqual(save_diff.status_code, 200)
            new_id, new_secret, _ = gdrive.get_oauth_credentials(self.token_path)
            self.assertEqual(new_id, "9999999999-other.apps.googleusercontent.com")
            self.assertEqual(new_secret, "")

    def test_upload_list_refresh_and_restore_encrypted_backup(self) -> None:
        record_id = self._seed_sample_record()

        # Seed expired access token + valid refresh token to verify auto-refresh
        self.token_path.write_text(
            json.dumps(
                {
                    "client_id": "test-client-id.apps.googleusercontent.com",
                    "client_secret": "test-client-secret",
                    "access_token": "expired_token",
                    "refresh_token": "valid_refresh_token",
                    "expires_at": time.time() - 300,
                    "account_email": "collector@example.com",
                }
            ),
            encoding="utf-8",
        )

        uploaded_store: dict[str, bytes] = {}
        refresh_calls = {"count": 0}

        def handler(method: str, url: str, kwargs: dict[str, Any]) -> _MockResponse:
            if url == gdrive.GOOGLE_TOKEN_URL:
                refresh_calls["count"] += 1
                return _MockResponse(
                    200,
                    json_data={"access_token": "fresh_access_token", "expires_in": 3600},
                )
            if method == "GET" and url == f"{gdrive.DRIVE_API_BASE}/files":
                q = (kwargs.get("params") or {}).get("q", "")
                if "mimeType='application/vnd.google-apps.folder'" in q:
                    return _MockResponse(200, json_data={"files": []})
                return _MockResponse(
                    200,
                    json_data={
                        "files": [
                            {
                                "id": "drive_file_1",
                                "name": "vinyl-backup-20261218.zip",
                                "size": str(len(uploaded_store.get("drive_file_1", b""))),
                                "modifiedTime": "2026-12-18T12:00:00.000Z",
                                "webViewLink": "https://drive.google.com/file/d/drive_file_1/view",
                            },
                            {
                                "id": "ignore_txt",
                                "name": "readme.txt",
                                "size": "12",
                                "modifiedTime": "2026-12-18T11:00:00.000Z",
                            },
                        ]
                    },
                )
            if method == "POST" and url == f"{gdrive.DRIVE_API_BASE}/files":
                return _MockResponse(200, json_data={"id": "folder_abc"})
            if method == "GET" and url == f"{gdrive.DRIVE_API_BASE}/files/folder_abc":
                return _MockResponse(200, json_data={"id": "folder_abc", "trashed": False})
            if method == "POST" and url == f"{gdrive.DRIVE_UPLOAD_BASE}/files":
                raw_body: bytes = kwargs["content"]
                marker = b"Content-Type: application/zip\r\n\r\n"
                start = raw_body.index(marker) + len(marker)
                end = raw_body.rindex(b"\r\n--vinyl_archive_")
                zip_bytes = raw_body[start:end]
                uploaded_store["drive_file_1"] = zip_bytes
                return _MockResponse(
                    200,
                    json_data={
                        "id": "drive_file_1",
                        "name": "vinyl-backup-20261218.zip",
                        "size": str(len(zip_bytes)),
                        "modifiedTime": "2026-12-18T12:00:00.000Z",
                        "webViewLink": "https://drive.google.com/file/d/drive_file_1/view",
                    },
                )
            if method == "GET" and url == f"{gdrive.DRIVE_API_BASE}/files/drive_file_1":
                return _MockResponse(200, content=uploaded_store["drive_file_1"])
            raise AssertionError(f"Unexpected HTTP call: {method} {url} {kwargs}")

        with patch("app.gdrive.TOKEN_FILE_PATH", self.token_path), patch(
            "app.backup.DB_PATH", self.db_path
        ), patch("app.backup.COVERS_DIR", self.covers_dir), patch(
            "app.crud.COVERS_DIR", self.covers_dir
        ), patch(
            "app.gdrive.httpx.Client",
            side_effect=lambda *a, **kw: _MockHttpxClient(handler, *a, **kw),
        ):
            # Invalid password (> 8 chars) rejected before uploading
            bad_pwd = self.client.post("/api/gdrive/backup/upload", json={"password": "toolongpassword"})
            self.assertEqual(bad_pwd.status_code, 400)

            # Upload password-protected backup (triggers token refresh once)
            up_res = self.client.post("/api/gdrive/backup/upload", json={"password": "Vinyl88"})
            self.assertEqual(up_res.status_code, 200)
            up_body = up_res.json()
            self.assertTrue(up_body["encrypted"])
            self.assertEqual(up_body["id"], "drive_file_1")
            self.assertEqual(refresh_calls["count"], 1)

            # Ensure uploaded .zip NEVER contains gdrive_token.json
            with zipfile.ZipFile(io.BytesIO(uploaded_store["drive_file_1"]), "r") as zf:
                names = zf.namelist()
                self.assertIn("data/vinyl.db", names)
                self.assertIn(f"covers/{record_id}.jpg", names)
                self.assertFalse(any("gdrive_token" in n for n in names))

            # List backups (should filter out non-.zip files)
            list_res = self.client.get("/api/gdrive/backups")
            self.assertEqual(list_res.status_code, 200)
            files = list_res.json()
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0]["id"], "drive_file_1")
            self.assertEqual(files[0]["name"], "vinyl-backup-20261218.zip")

            # Delete record locally so we can verify restore brings it back
            del_res = self.client.delete(f"/api/records/{record_id}")
            self.assertEqual(del_res.status_code, 200)
            self.assertEqual(len(self.client.get("/api/records").json()), 0)
            self.assertFalse((self.covers_dir / f"{record_id}.jpg").exists())

            # Restore without password -> 401
            no_pwd = self.client.post("/api/gdrive/backup/restore", json={"file_id": "drive_file_1"})
            self.assertEqual(no_pwd.status_code, 401)

            # Restore with wrong password -> 400
            wrong_pwd = self.client.post(
                "/api/gdrive/backup/restore",
                json={"file_id": "drive_file_1", "password": "Wrong12"},
            )
            self.assertEqual(wrong_pwd.status_code, 400)

            # Restore with correct password -> 200
            ok_restore = self.client.post(
                "/api/gdrive/backup/restore",
                json={"file_id": "drive_file_1", "password": "Vinyl88"},
            )
            self.assertEqual(ok_restore.status_code, 200)
            restored = ok_restore.json()
            self.assertEqual(restored["records_count"], 1)
            self.assertEqual(restored["covers_count"], 1)

            detail = self.client.get(f"/api/records/{record_id}").json()
            self.assertEqual(detail["title"], "Thousand Knives")
            self.assertTrue((self.covers_dir / f"{record_id}.jpg").is_file())


if __name__ == "__main__":
    unittest.main()
