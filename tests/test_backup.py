"""Tests for Phase 5: .zip backup export (unencrypted & 1-8 alnum password) and safe restore."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
from typing import Iterator
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient

from app.database import get_db, init_db
from app.main import app, get_db_connection


class TestBackupExportAndImport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.db_path = self.tmp_path / "vinyl.db"
        self.covers_dir = self.tmp_path / "covers"
        self.covers_dir.mkdir(parents=True, exist_ok=True)
        (self.covers_dir / ".gitkeep").write_text("", encoding="utf-8")
        init_db(self.db_path)

        def override_get_db() -> Iterator[sqlite3.Connection]:
            with get_db(self.db_path) as conn:
                yield conn

        app.dependency_overrides[get_db_connection] = override_get_db
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self._tmpdir.cleanup()

    def _seed_sample_data(self) -> int:
        res = self.client.post(
            "/api/records",
            json={
                "artist": "Yellow Magic Orchestra",
                "title": "Solid State Survivor",
                "year": 1979,
                "location": "C-1",
                "tracks": [
                    {"disc_no": 1, "position": "A1", "title": "Technopolis", "duration": "4:14"},
                    {"disc_no": 1, "position": "A3", "title": "Rydeen", "duration": "4:26"},
                ],
            },
        )
        self.assertEqual(res.status_code, 201)
        record_id = res.json()["id"]

        cover_bytes = b"\xff\xd8\xff\xe0FAKEJPEGDATA1234567890"
        (self.covers_dir / f"{record_id}.jpg").write_bytes(cover_bytes)
        with get_db(self.db_path) as conn:
            conn.execute(
                "UPDATE records SET cover_path = ? WHERE id = ?",
                (f"/covers/{record_id}.jpg", record_id),
            )
            conn.commit()
        return record_id

    def test_unencrypted_export_delete_and_restore(self) -> None:
        record_id = self._seed_sample_data()

        with patch("app.backup.DB_PATH", self.db_path), patch(
            "app.backup.COVERS_DIR", self.covers_dir
        ):
            export_res = self.client.get("/api/backup/export")
        self.assertEqual(export_res.status_code, 200)
        self.assertEqual(export_res.headers["content-type"], "application/zip")
        self.assertIn("vinyl-backup-", export_res.headers["content-disposition"])
        zip_bytes = export_res.content

        # Delete the record and verify cover is gone
        with patch("app.crud.COVERS_DIR", self.covers_dir):
            del_res = self.client.delete(f"/api/records/{record_id}")
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(len(self.client.get("/api/records").json()), 0)
        self.assertFalse((self.covers_dir / f"{record_id}.jpg").exists())

        # Restore from the exported .zip
        with patch("app.backup.DB_PATH", self.db_path), patch(
            "app.backup.COVERS_DIR", self.covers_dir
        ):
            imp_res = self.client.post(
                "/api/backup/import",
                files={"file": ("backup.zip", zip_bytes, "application/zip")},
            )
        self.assertEqual(imp_res.status_code, 200)
        body = imp_res.json()
        self.assertEqual(body["records_count"], 1)
        self.assertEqual(body["covers_count"], 1)

        # Verify record, tracks, cover, and .gitkeep are all intact
        detail = self.client.get(f"/api/records/{record_id}").json()
        self.assertEqual(detail["title"], "Solid State Survivor")
        self.assertEqual(len(detail["tracks"]), 2)
        self.assertTrue((self.covers_dir / f"{record_id}.jpg").is_file())
        self.assertTrue((self.covers_dir / ".gitkeep").is_file())

    def test_password_protected_export_interop_and_restore(self) -> None:
        record_id = self._seed_sample_data()

        with patch("app.backup.DB_PATH", self.db_path), patch(
            "app.backup.COVERS_DIR", self.covers_dir
        ):
            export_res = self.client.post(
                "/api/backup/export",
                json={"password": "Ab123456"},
            )
        self.assertEqual(export_res.status_code, 200)
        enc_zip_bytes = export_res.content

        # Verify ZIP flags mark entries as encrypted
        with zipfile.ZipFile(BytesIO(enc_zip_bytes), "r") as zf:
            self.assertTrue(all((info.flag_bits & 0x1) != 0 for info in zf.infolist()))

        # If system unzip binary exists, verify full OS-level interoperability
        unzip_bin = shutil.which("unzip")
        if unzip_bin:
            test_zip_path = self.tmp_path / "encrypted.zip"
            test_zip_path.write_bytes(enc_zip_bytes)
            proc = subprocess.run(
                [unzip_bin, "-t", "-P", "Ab123456", str(test_zip_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"unzip -t failed: {proc.stderr}")

        # Delete local record & cover before testing restore
        with patch("app.crud.COVERS_DIR", self.covers_dir):
            self.client.delete(f"/api/records/{record_id}")
        self.assertEqual(len(self.client.get("/api/records").json()), 0)

        with patch("app.backup.DB_PATH", self.db_path), patch(
            "app.backup.COVERS_DIR", self.covers_dir
        ):
            # 1) Missing password -> 401
            no_pwd = self.client.post(
                "/api/backup/import",
                files={"file": ("enc.zip", enc_zip_bytes, "application/zip")},
            )
            self.assertEqual(no_pwd.status_code, 401)

            # 2) Wrong password -> 400
            bad_pwd = self.client.post(
                "/api/backup/import",
                files={"file": ("enc.zip", enc_zip_bytes, "application/zip")},
                data={"password": "Wrong999"},
            )
            self.assertEqual(bad_pwd.status_code, 400)

            # 3) Correct password -> 200 & fully restored
            ok_res = self.client.post(
                "/api/backup/import",
                files={"file": ("enc.zip", enc_zip_bytes, "application/zip")},
                data={"password": "Ab123456"},
            )
        self.assertEqual(ok_res.status_code, 200)
        self.assertEqual(ok_res.json()["records_count"], 1)
        self.assertEqual(ok_res.json()["covers_count"], 1)
        self.assertTrue((self.covers_dir / f"{record_id}.jpg").is_file())
        self.assertEqual(self.client.get(f"/api/records/{record_id}").status_code, 200)

    def test_password_validation_and_malformed_zip_guards(self) -> None:
        with patch("app.backup.DB_PATH", self.db_path), patch(
            "app.backup.COVERS_DIR", self.covers_dir
        ):
            # Valid 1-char and 8-char alphanumeric passwords succeed
            self.assertEqual(
                self.client.post("/api/backup/export", json={"password": "a"}).status_code,
                200,
            )
            self.assertEqual(
                self.client.post("/api/backup/export", json={"password": "Z9a8B7c6"}).status_code,
                200,
            )
            # Invalid passwords (>8 chars, symbol, non-ASCII) fail with 400
            for bad in ("123456789", "abc-123", "abc 12", "密碼123"):
                res = self.client.post("/api/backup/export", json={"password": bad})
                self.assertEqual(res.status_code, 400, f"Expected 400 for password={bad!r}")

            # Non-zip upload -> 400
            self.assertEqual(
                self.client.post(
                    "/api/backup/import",
                    files={"file": ("not.zip", b"plain text", "application/zip")},
                ).status_code,
                400,
            )

            # Zip without vinyl.db -> 400
            buf_missing = BytesIO()
            with zipfile.ZipFile(buf_missing, "w") as zf:
                zf.writestr("hello.txt", "hi")
            self.assertEqual(
                self.client.post(
                    "/api/backup/import",
                    files={"file": ("missing.zip", buf_missing.getvalue(), "application/zip")},
                ).status_code,
                400,
            )

            # Zip Slip traversal -> 400
            buf_slip = BytesIO()
            with zipfile.ZipFile(buf_slip, "w") as zf:
                zf.writestr("../evil.txt", "boom")
            self.assertEqual(
                self.client.post(
                    "/api/backup/import",
                    files={"file": ("slip.zip", buf_slip.getvalue(), "application/zip")},
                ).status_code,
                400,
            )


if __name__ == "__main__":
    unittest.main()
