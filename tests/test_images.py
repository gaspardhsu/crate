"""Tests for cover image resizing/compression, local upload, and URL download."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import sqlite3
import tempfile
from typing import Iterator
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from PIL import Image

from app.database import get_db, init_db
from app.images import InvalidImageError, download_and_save_cover, process_and_save_cover
from app.main import app, get_db_connection


def _make_png_bytes(width: int, height: int, mode: str = "RGBA") -> bytes:
    buf = BytesIO()
    color = (220, 120, 30, 180) if mode == "RGBA" else (220, 120, 30)
    img = Image.new(mode, (width, height), color)
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestCoverImages(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.db_path = self.tmp_path / "test_vinyl.db"
        self.covers_dir = self.tmp_path / "covers"
        self.covers_dir.mkdir(parents=True, exist_ok=True)
        init_db(self.db_path)

        def override_get_db() -> Iterator[sqlite3.Connection]:
            with get_db(self.db_path) as conn:
                yield conn

        app.dependency_overrides[get_db_connection] = override_get_db
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self._tmpdir.cleanup()

    def test_resize_rgba_png_to_max_800px_jpeg(self) -> None:
        raw_png = _make_png_bytes(1600, 1200, mode="RGBA")
        rel_path = process_and_save_cover(raw_png, record_id=42, covers_dir=self.covers_dir)
        self.assertEqual(rel_path, "/covers/42.jpg")

        saved_file = self.covers_dir / "42.jpg"
        self.assertTrue(saved_file.is_file())
        with Image.open(saved_file) as saved_img:
            self.assertEqual(saved_img.format, "JPEG")
            self.assertEqual(saved_img.mode, "RGB")
            self.assertEqual(saved_img.size, (800, 600))

    def test_invalid_image_raises_error(self) -> None:
        with self.assertRaises(InvalidImageError):
            process_and_save_cover(b"not-an-image", record_id=1, covers_dir=self.covers_dir)

    def test_upload_local_cover_endpoint(self) -> None:
        create_res = self.client.post(
            "/api/records",
            json={"artist": "Nujabes", "title": "Modal Soul", "location": "A-3"},
        )
        self.assertEqual(create_res.status_code, 201)
        record_id = create_res.json()["id"]

        png_bytes = _make_png_bytes(1200, 1200, mode="RGB")
        with patch("app.images.COVERS_DIR", self.covers_dir):
            upload_res = self.client.post(
                f"/api/records/{record_id}/cover",
                files={"file": ("cover.png", png_bytes, "image/png")},
            )
        self.assertEqual(upload_res.status_code, 200)
        body = upload_res.json()
        self.assertEqual(body["cover_path"], f"/covers/{record_id}.jpg")
        self.assertTrue((self.covers_dir / f"{record_id}.jpg").is_file())

        # Invalid file returns 400
        bad_res = self.client.post(
            f"/api/records/{record_id}/cover",
            files={"file": ("bad.txt", b"hello world", "text/plain")},
        )
        self.assertEqual(bad_res.status_code, 400)

    def test_create_record_with_cover_url_downloads_and_compresses(self) -> None:
        png_bytes = _make_png_bytes(1000, 1000, mode="RGB")
        mock_response = MagicMock()
        mock_response.content = png_bytes
        mock_response.raise_for_status.return_value = None

        mock_client = MagicMock()
        mock_client.__enter__.return_value.get.return_value = mock_response

        with patch("app.images.COVERS_DIR", self.covers_dir), patch(
            "app.images.httpx.Client", return_value=mock_client
        ):
            res = self.client.post(
                "/api/records",
                json={
                    "artist": "坂本龍一",
                    "title": "Merry Christmas Mr. Lawrence",
                    "cover_url": "https://example.com/cover.png",
                },
            )
        self.assertEqual(res.status_code, 201)
        data = res.json()
        self.assertEqual(data["cover_path"], f"/covers/{data['id']}.jpg")
        saved_file = self.covers_dir / f"{data['id']}.jpg"
        self.assertTrue(saved_file.is_file())
        with Image.open(saved_file) as img:
            self.assertEqual(img.size, (800, 800))

    def test_download_cover_failure_is_tolerant(self) -> None:
        with patch("app.images.COVERS_DIR", self.covers_dir):
            result = download_and_save_cover("not-a-valid-url", record_id=99)
        self.assertIsNone(result)

    def test_download_cover_blocks_private_and_loopback_urls(self) -> None:
        with patch("app.images.COVERS_DIR", self.covers_dir), patch(
            "app.images.httpx.Client"
        ) as mock_client:
            for bad_url in (
                "http://127.0.0.1:8000/secret.jpg",
                "http://localhost/secret.jpg",
                "http://192.168.1.10/cover.jpg",
                "http://169.254.169.254/latest/meta-data/",
            ):
                self.assertIsNone(download_and_save_cover(bad_url, record_id=99))
            mock_client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
