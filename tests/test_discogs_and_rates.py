"""Tests for Phase 4: Discogs API proxy/parser and live exchange rate refresh."""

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
from app.discogs import parse_release_payload
from app.main import app, get_db_connection


def _make_jpeg_bytes(width: int = 1200, height: int = 1200) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), (180, 40, 100)).save(buf, format="JPEG")
    return buf.getvalue()


class TestDiscogsAndRates(unittest.TestCase):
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

    def test_missing_or_placeholder_token_returns_clear_error(self) -> None:
        missing_token_file = Path(self._tmpdir.name) / "missing_discogs_token.json"
        with patch("app.discogs.DISCOGS_TOKEN_FILE", missing_token_file), patch.dict(
            "os.environ", {"DISCOGS_TOKEN": "your_personal_access_token_here"}, clear=False
        ), patch("app.discogs.load_dotenv"):
            res = self.client.get("/api/discogs/search", params={"q": "Kind of Blue"})
        self.assertEqual(res.status_code, 503)
        self.assertIn("Discogs Token", res.json()["detail"])

    def test_smart_barcode_and_keyword_search(self) -> None:
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "results": [
                {
                    "id": 123456,
                    "title": "Utada Hikaru - First Love",
                    "year": "1999",
                    "country": "Japan",
                    "label": ["Eastworld (2)"],
                    "catno": "TOJT-24141",
                    "format": ["Vinyl", "2LP", "Album"],
                    "barcode": ["4988006159945"],
                    "thumb": "https://i.discogs.com/thumb.jpg",
                    "cover_image": "https://i.discogs.com/cover.jpg",
                }
            ]
        }
        mock_client = MagicMock()
        mock_client.__enter__.return_value.get.return_value = mock_response

        with patch.dict(
            "os.environ",
            {"DISCOGS_TOKEN": "real_test_token", "DISCOGS_USER_AGENT": "VinylArchiveTest/1.0"},
            clear=False,
        ), patch("app.discogs.load_dotenv"), patch(
            "app.discogs.httpx.Client", return_value=mock_client
        ):
            # 13-digit barcode query -> sends barcode param
            res_barcode = self.client.get("/api/discogs/search", params={"q": "4988-0061-59945"})
            self.assertEqual(res_barcode.status_code, 200)
            items = res_barcode.json()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["label"], "Eastworld")
            self.assertEqual(items[0]["year"], 1999)

            call_kwargs = mock_client.__enter__.return_value.get.call_args.kwargs
            self.assertEqual(call_kwargs["params"]["barcode"], "4988006159945")
            self.assertEqual(call_kwargs["params"]["type"], "release")
            self.assertEqual(call_kwargs["params"]["format"], "Vinyl")
            self.assertEqual(call_kwargs["headers"]["Authorization"], "Discogs token=real_test_token")
            self.assertEqual(call_kwargs["headers"]["User-Agent"], "VinylArchiveTest/1.0")

            # Keyword query -> sends q param
            res_kw = self.client.get("/api/discogs/search", params={"q": "ALR-6022"})
            self.assertEqual(res_kw.status_code, 200)
            kw_kwargs = mock_client.__enter__.return_value.get.call_args.kwargs
            self.assertEqual(kw_kwargs["params"]["q"], "ALR-6022")
            self.assertNotIn("barcode", kw_kwargs["params"])

    def test_discogs_401_and_429_errors(self) -> None:
        for code, expected_snippet in [(401, "驗證失敗"), (429, "Rate Limit")]:
            mock_response = MagicMock()
            mock_response.status_code = code
            mock_client = MagicMock()
            mock_client.__enter__.return_value.get.return_value = mock_response

            with patch.dict("os.environ", {"DISCOGS_TOKEN": "bad_token"}, clear=False), patch(
                "app.discogs.load_dotenv"
            ), patch("app.discogs.httpx.Client", return_value=mock_client):
                res = self.client.get("/api/discogs/search", params={"q": "YMO"})
            self.assertEqual(res.status_code, code)
            self.assertIn(expected_snippet, res.json()["detail"])

    def test_parse_release_payload_and_save_with_cover_compression(self) -> None:
        raw_release = {
            "id": 987654,
            "title": "Solid State Survivor",
            "year": 1979,
            "country": "Japan",
            "artists": [{"name": "Yellow Magic Orchestra (2)"}],
            "labels": [{"name": "Alfa (3)", "catno": "ALR-6022"}],
            "identifiers": [{"type": "Barcode", "value": "4988001000001"}],
            "formats": [
                {
                    "name": "Vinyl",
                    "qty": "2",
                    "descriptions": ["LP", "Album", "Reissue", "Gatefold"],
                    "text": "180g Japan Obi",
                }
            ],
            "images": [
                {"type": "secondary", "uri": "https://i.discogs.com/secondary.jpg"},
                {"type": "primary", "uri": "https://i.discogs.com/primary.jpg"},
            ],
            "tracklist": [
                {"type_": "heading", "title": "Disc 1"},
                {"type_": "track", "position": "A1", "title": "Technopolis", "duration": "4:14"},
                {"type_": "track", "position": "B1", "title": "Behind The Mask", "duration": "3:36"},
                {"type_": "heading", "title": "Disc 2"},
                {"type_": "track", "position": "C1", "title": "Rydeen (Live)", "duration": "4:40"},
            ],
        }

        parsed = parse_release_payload(raw_release)
        self.assertEqual(parsed["artist"], "Yellow Magic Orchestra")
        self.assertEqual(parsed["label"], "Alfa")
        self.assertEqual(parsed["catalog_no"], "ALR-6022")
        self.assertEqual(parsed["barcode"], "4988001000001")
        self.assertEqual(parsed["disc_count"], 2)
        self.assertEqual(parsed["format"], "2LP")
        self.assertEqual(parsed["edition"], "Reissue, Gatefold, 180g Japan Obi")
        self.assertEqual(parsed["cover_url"], "https://i.discogs.com/primary.jpg")
        self.assertEqual(len(parsed["tracks"]), 3)
        self.assertEqual([(t["disc_no"], t["position"]) for t in parsed["tracks"]], [(1, "A1"), (1, "B1"), (2, "C1")])

        # Test /api/discogs/releases/{id} endpoint and saving into /api/records with compressed cover
        mock_release_res = MagicMock()
        mock_release_res.status_code = 200
        mock_release_res.json.return_value = raw_release
        mock_discogs_client = MagicMock()
        mock_discogs_client.__enter__.return_value.get.return_value = mock_release_res

        with patch.dict("os.environ", {"DISCOGS_TOKEN": "real_token"}, clear=False), patch(
            "app.discogs.load_dotenv"
        ), patch("app.discogs.httpx.Client", return_value=mock_discogs_client):
            rel_res = self.client.get("/api/discogs/releases/987654")
        self.assertEqual(rel_res.status_code, 200)
        rel_payload = rel_res.json()

        mock_img_res = MagicMock()
        mock_img_res.content = _make_jpeg_bytes(1400, 1400)
        mock_img_res.raise_for_status.return_value = None
        mock_img_client = MagicMock()
        mock_img_client.__enter__.return_value.get.return_value = mock_img_res

        with patch("app.images.COVERS_DIR", self.covers_dir), patch(
            "app.images.httpx.Client", return_value=mock_img_client
        ):
            save_res = self.client.post("/api/records", json=rel_payload)
        self.assertEqual(save_res.status_code, 201)
        saved = save_res.json()
        self.assertEqual(saved["cover_path"], f"/covers/{saved['id']}.jpg")
        saved_cover = self.covers_dir / f"{saved['id']}.jpg"
        self.assertTrue(saved_cover.is_file())
        with Image.open(saved_cover) as img:
            self.assertEqual(img.size, (800, 800))

    def test_refresh_exchange_rates_endpoint(self) -> None:
        # Insert 1 record in JPY (10,000 JPY)
        self.client.post(
            "/api/records",
            json={
                "artist": "YMO",
                "title": "BGM",
                "purchase_price": 10000,
                "purchase_currency": "JPY",
            },
        )

        # Mock open.er-api.com: 1 TWD = 0.03125 USD (=32.0), 1 TWD = 5.0 JPY (=0.2), etc.
        mock_rate_res = MagicMock()
        mock_rate_res.raise_for_status.return_value = None
        mock_rate_res.json.return_value = {
            "result": "success",
            "base_code": "TWD",
            "rates": {"TWD": 1, "USD": 0.03125, "JPY": 5.0, "EUR": 0.0285714, "GBP": 0.025},
        }
        mock_rate_client = MagicMock()
        mock_rate_client.__enter__.return_value.get.return_value = mock_rate_res

        with patch("app.rates.httpx.Client", return_value=mock_rate_client):
            res = self.client.post("/api/settings/refresh-rates")
        self.assertEqual(res.status_code, 200)
        settings = res.json()
        self.assertEqual(settings["exchange_rates"]["USD"], 32.0)
        self.assertEqual(settings["exchange_rates"]["JPY"], 0.2)
        self.assertEqual(settings["exchange_rates"]["GBP"], 40.0)
        self.assertIsNotNone(settings["rates_updated_at"])

        # Spending summary should now use JPY=0.2 -> 10,000 * 0.2 = 2,000 TWD
        stats = self.client.get("/api/stats/spending").json()
        self.assertEqual(stats["total_amount"], 2000.0)


if __name__ == "__main__":
    unittest.main()
