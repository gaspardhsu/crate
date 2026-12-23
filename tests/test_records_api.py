"""Integration tests for Phase 2: FastAPI CRUD endpoints and CORS headers."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
from typing import Iterator
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.database import get_db, init_db
from app.main import app, get_db_connection


class TestRecordsAPI(unittest.TestCase):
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

    def _sample_record_1(self) -> dict:
        return {
            "artist": "Miles Davis",
            "title": "Kind of Blue",
            "year": 1959,
            "disc_count": 1,
            "format": "LP",
            "label": "Columbia",
            "catalog_no": "CS 8163",
            "barcode": "074640816314",
            "country": "US",
            "edition": "Reissue",
            "location": "A-1",
            "media_condition": "NM",
            "sleeve_condition": "VG+",
            "purchase_date": "2026-01-15",
            "purchase_price": 1200,
            "purchase_currency": "TWD",
            "purchase_platform": "誠品音樂",
            "notes": "經典爵士",
            "tracks": [
                {"disc_no": 1, "position": "A1", "title": "So What", "duration": "9:22"},
                {"disc_no": 1, "position": "A2", "title": "Freddie Freeloader", "duration": "9:46"},
                {"disc_no": 1, "position": "B1", "title": "All Blues", "duration": "11:33"},
            ],
        }

    def _sample_record_2(self) -> dict:
        return {
            "artist": "Utada Hikaru",
            "title": "First Love",
            "year": 1999,
            "disc_count": 2,
            "format": "2LP",
            "label": "Eastworld",
            "catalog_no": "TOJT-24141",
            "barcode": "4988006159945",
            "country": "Japan",
            "edition": "1st Press",
            "location": "B-3",
            "media_condition": "VG+",
            "sleeve_condition": "VG+",
            "purchase_date": "2026-02-20",
            "purchase_price": 2800,
            "purchase_currency": "TWD",
            "purchase_platform": "Discogs",
            "tracks": [
                {"disc_no": 1, "position": "A1", "title": "Automatic", "duration": "5:28"},
                {"disc_no": 2, "position": "C1", "title": "First Love", "duration": "4:17"},
            ],
        }

    def test_full_crud_search_filter_and_sort(self) -> None:
        # 1. Create two records
        res1 = self.client.post("/api/records", json=self._sample_record_1())
        self.assertEqual(res1.status_code, 201)
        rec1 = res1.json()
        self.assertEqual(rec1["artist"], "Miles Davis")
        self.assertEqual(rec1["location"], "A-1")
        self.assertEqual(len(rec1["tracks"]), 3)

        res2 = self.client.post("/api/records", json=self._sample_record_2())
        self.assertEqual(res2.status_code, 201)
        rec2 = res2.json()
        self.assertEqual(rec2["disc_count"], 2)
        self.assertEqual(len(rec2["tracks"]), 2)

        # 2. List all records
        list_res = self.client.get("/api/records")
        self.assertEqual(list_res.status_code, 200)
        items = list_res.json()
        self.assertEqual(len(items), 2)
        self.assertEqual({item["track_count"] for item in items}, {2, 3})

        # 3. Search by track title, catalog_no, barcode, location
        for query, expected_title in [
            ("Freddie Freeloader", "Kind of Blue"),
            ("TOJT-24141", "First Love"),
            ("4988006159945", "First Love"),
            ("A-1", "Kind of Blue"),
        ]:
            search_res = self.client.get("/api/records", params={"q": query})
            self.assertEqual(search_res.status_code, 200)
            results = search_res.json()
            self.assertEqual(len(results), 1, f"Failed for q={query}")
            self.assertEqual(results[0]["title"], expected_title)

        # 4. Filter by country, year, media_condition, purchase_platform
        filter_res = self.client.get(
            "/api/records",
            params={
                "country": "Japan",
                "year": 1999,
                "media_condition": "VG+",
                "purchase_platform": "Discogs",
            },
        )
        self.assertEqual(filter_res.status_code, 200)
        self.assertEqual(len(filter_res.json()), 1)
        self.assertEqual(filter_res.json()[0]["title"], "First Love")

        # 5. Sort by year_asc and location_desc
        sort_year = self.client.get("/api/records", params={"sort": "year_asc"}).json()
        self.assertEqual([r["year"] for r in sort_year], [1959, 1999])

        sort_loc = self.client.get("/api/records", params={"sort": "location_desc"}).json()
        self.assertEqual([r["location"] for r in sort_loc], ["B-3", "A-1"])

        # 6. Read filter options
        opts_res = self.client.get("/api/records/filters")
        self.assertEqual(opts_res.status_code, 200)
        opts = opts_res.json()
        self.assertEqual(opts["countries"], ["Japan", "US"])
        self.assertEqual(opts["years"], [1999, 1959])
        self.assertEqual(opts["platforms"], ["Discogs", "誠品音樂"])
        self.assertEqual(opts["media_conditions"], ["NM", "VG+"])

        # 7. Read single detail
        detail_res = self.client.get(f"/api/records/{rec2['id']}")
        self.assertEqual(detail_res.status_code, 200)
        detail = detail_res.json()
        self.assertEqual([t["position"] for t in detail["tracks"]], ["A1", "C1"])

        # 8. Update record (preserving tracks when omitted)
        update_payload = self._sample_record_1()
        update_payload.pop("tracks")
        update_payload["location"] = "A-9"
        put_res = self.client.put(f"/api/records/{rec1['id']}", json=update_payload)
        self.assertEqual(put_res.status_code, 200)
        updated = put_res.json()
        self.assertEqual(updated["location"], "A-9")
        self.assertEqual(len(updated["tracks"]), 3)

        # 9. Update record (replacing tracks when provided)
        update_payload["tracks"] = [
            {"disc_no": 1, "position": "A1", "title": "Blue in Green", "duration": "5:37"}
        ]
        put_res2 = self.client.put(f"/api/records/{rec1['id']}", json=update_payload)
        self.assertEqual(put_res2.status_code, 200)
        self.assertEqual(len(put_res2.json()["tracks"]), 1)
        self.assertEqual(put_res2.json()["tracks"][0]["title"], "Blue in Green")

        # 10. Delete record and verify local cover file cleanup & cascade
        cover_file = self.covers_dir / f"{rec1['id']}.jpg"
        cover_file.write_bytes(b"fake-jpg-data")
        with get_db(self.db_path) as conn:
            conn.execute(
                "UPDATE records SET cover_path = ? WHERE id = ?",
                (f"/covers/{rec1['id']}.jpg", rec1["id"]),
            )
            conn.commit()

        with patch("app.crud.COVERS_DIR", self.covers_dir):
            del_res = self.client.delete(f"/api/records/{rec1['id']}")
        self.assertEqual(del_res.status_code, 200)
        self.assertFalse(cover_file.exists())

        # Record is gone and tracks are cascaded
        self.assertEqual(self.client.get(f"/api/records/{rec1['id']}").status_code, 404)
        with get_db(self.db_path) as conn:
            remaining_tracks = conn.execute(
                "SELECT COUNT(*) FROM tracks WHERE record_id = ?", (rec1["id"],)
            ).fetchone()[0]
            self.assertEqual(remaining_tracks, 0)

    def test_not_found_validation_and_cors(self) -> None:
        self.assertEqual(self.client.get("/api/records/9999").status_code, 404)
        self.assertEqual(
            self.client.put(
                "/api/records/9999",
                json={"artist": "A", "title": "B"},
            ).status_code,
            404,
        )
        self.assertEqual(self.client.delete("/api/records/9999").status_code, 404)

        # Validation error for blank artist
        bad_res = self.client.post("/api/records", json={"artist": "   ", "title": "Album"})
        self.assertEqual(bad_res.status_code, 422)

        # CORS headers present on preflight and normal requests
        cors_res = self.client.get(
            "/api/records",
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(cors_res.status_code, 200)
        self.assertEqual(cors_res.headers.get("access-control-allow-origin"), "*")

    def test_concurrent_requests_across_threads(self) -> None:
        self.client.post("/api/records", json=self._sample_record_1())

        def hit(path: str) -> int:
            return self.client.get(path).status_code

        paths = ["/api/records/filters", "/api/records?sort=created_desc"] * 6
        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(hit, paths))
        self.assertEqual(statuses, [200] * len(paths))

    def test_sold_record_ignores_location(self) -> None:
        payload = self._sample_record_1()
        payload["is_sold"] = True
        payload["location"] = "A-1"
        res = self.client.post("/api/records", json=payload)
        self.assertEqual(res.status_code, 201)
        data = res.json()
        self.assertTrue(data["is_sold"])
        self.assertIsNone(data["location"])

        # Searching by the ignored location should not match the sold record
        search_res = self.client.get("/api/records", params={"q": "A-1"})
        self.assertEqual(search_res.status_code, 200)
        self.assertEqual(len(search_res.json()), 0)

        # Unmarking sold allows setting a shelf location again
        payload["is_sold"] = False
        payload["location"] = "C-4"
        upd_res = self.client.put(f"/api/records/{data['id']}", json=payload)
        self.assertEqual(upd_res.status_code, 200)
        self.assertFalse(upd_res.json()["is_sold"])
        self.assertEqual(upd_res.json()["location"], "C-4")

    def test_field_suggestions_endpoint(self) -> None:
        self.client.post("/api/records", json=self._sample_record_1())
        self.client.post("/api/records", json=self._sample_record_2())

        sold = self._sample_record_1()
        sold["artist"] = "Miles Davis"
        sold["title"] = "Bitches Brew"
        sold["location"] = "Z-9"
        sold["is_sold"] = True
        self.client.post("/api/records", json=sold)

        res = self.client.get("/api/records/suggestions")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["artists"], ["Miles Davis", "Utada Hikaru"])
        self.assertEqual(body["labels"], ["Columbia", "Eastworld"])
        self.assertEqual(body["countries"], ["Japan", "US"])
        self.assertEqual(body["locations"], ["A-1", "B-3"])
        self.assertEqual(body["formats"], ["2LP", "LP"])
        self.assertEqual(body["editions"], ["1st Press", "Reissue"])
        self.assertEqual(body["platforms"], ["Discogs", "誠品音樂"])
        self.assertEqual(body["conditions"], ["NM", "VG+"])

    def test_settings_and_spending_summary_currency_conversion(self) -> None:
        # Default settings
        get_res = self.client.get("/api/settings")
        self.assertEqual(get_res.status_code, 200)
        self.assertEqual(get_res.json()["site_title"], "Crate")
        self.assertEqual(get_res.json()["theme"], "hmv")
        self.assertEqual(get_res.json()["color_mode"], "light")
        self.assertEqual(get_res.json()["language"], "zh-TW")
        self.assertEqual(get_res.json()["display_currency"], "TWD")

        # Insert 2 held records (TWD + USD) and 1 sold record (should be excluded)
        r1 = self._sample_record_1()
        r1["purchase_price"] = 1000
        r1["purchase_currency"] = "TWD"
        self.client.post("/api/records", json=r1)

        r2 = self._sample_record_2()
        r2["purchase_price"] = 50
        r2["purchase_currency"] = "USD"
        self.client.post("/api/records", json=r2)

        r3 = self._sample_record_1()
        r3["title"] = "Sold Vinyl"
        r3["purchase_price"] = 9999
        r3["purchase_currency"] = "TWD"
        r3["is_sold"] = True
        self.client.post("/api/records", json=r3)

        # Default USD=32 -> 1000 + 50*32 = 2600 TWD
        stats_twd = self.client.get("/api/stats/spending").json()
        self.assertEqual(stats_twd["held_count"], 2)
        self.assertEqual(stats_twd["sold_count"], 1)
        self.assertEqual(stats_twd["display_currency"], "TWD")
        self.assertEqual(stats_twd["total_amount"], 2600.0)
        self.assertEqual(stats_twd["breakdown_by_currency"], {"TWD": 1000.0, "USD": 50.0})

        # Update site title, theme, switch display currency to USD, and change USD rate to 40
        put_res = self.client.put(
            "/api/settings",
            json={
                "site_title": "Lisa 的黑膠書房",
                "theme": "tower",
                "display_currency": "USD",
                "exchange_rates": {"TWD": 1.0, "USD": 40.0, "JPY": 0.2, "EUR": 35.0, "GBP": 41.0},
            },
        )
        self.assertEqual(put_res.status_code, 200)
        self.assertEqual(put_res.json()["site_title"], "Lisa 的黑膠書房")
        self.assertEqual(put_res.json()["theme"], "tower")

        # Verify all 4 record store themes are accepted and invalid theme is rejected
        for theme_code in ("hmv", "tower", "diskunion", "recofan"):
            theme_res = self.client.put(
                "/api/settings",
                json={
                    "site_title": "Lisa 的黑膠書房",
                    "theme": theme_code,
                    "display_currency": "USD",
                    "exchange_rates": {"TWD": 1.0, "USD": 40.0, "JPY": 0.2, "EUR": 35.0, "GBP": 41.0},
                },
            )
            self.assertEqual(theme_res.status_code, 200)
            self.assertEqual(theme_res.json()["theme"], theme_code)

        for cm in ("light", "dark", "auto"):
            cm_res = self.client.put(
                "/api/settings",
                json={
                    "site_title": "Lisa 的黑膠書房",
                    "theme": "recofan",
                    "color_mode": cm,
                    "display_currency": "USD",
                    "exchange_rates": {"TWD": 1.0, "USD": 40.0, "JPY": 0.2, "EUR": 35.0, "GBP": 41.0},
                },
            )
            self.assertEqual(cm_res.status_code, 200)
            self.assertEqual(cm_res.json()["color_mode"], cm)

        bad_cm = self.client.put(
            "/api/settings",
            json={
                "site_title": "Lisa 的黑膠書房",
                "theme": "recofan",
                "color_mode": "neon",
                "display_currency": "USD",
                "exchange_rates": {"TWD": 1.0, "USD": 40.0, "JPY": 0.2, "EUR": 35.0, "GBP": 41.0},
            },
        )
        self.assertEqual(bad_cm.status_code, 422)

        bad_theme_res = self.client.put(
            "/api/settings",
            json={
                "site_title": "Lisa 的黑膠書房",
                "theme": "unknown_shop",
                "display_currency": "TWD",
                "exchange_rates": {"TWD": 1.0, "USD": 40.0, "JPY": 0.2, "EUR": 35.0, "GBP": 41.0},
            },
        )
        self.assertEqual(bad_theme_res.status_code, 422)

        # Verify supported languages (zh-TW, en) are accepted (case-insensitive) and others rejected
        for lang_in, lang_expected in [
            ("zh-tw", "zh-TW"),
            ("EN", "en"),
        ]:
            lang_res = self.client.put(
                "/api/settings",
                json={
                    "site_title": "Lisa 的黑膠書房",
                    "theme": "tower",
                    "language": lang_in,
                    "display_currency": "USD",
                    "exchange_rates": {"TWD": 1.0, "USD": 40.0, "JPY": 0.2, "EUR": 35.0, "GBP": 41.0},
                },
            )
            self.assertEqual(lang_res.status_code, 200)
            self.assertEqual(lang_res.json()["language"], lang_expected)

        bad_lang_res = self.client.put(
            "/api/settings",
            json={
                "site_title": "Lisa 的黑膠書房",
                "theme": "tower",
                "language": "fr",
                "display_currency": "TWD",
                "exchange_rates": {"TWD": 1.0, "USD": 40.0, "JPY": 0.2, "EUR": 35.0, "GBP": 41.0},
            },
        )
        self.assertEqual(bad_lang_res.status_code, 422)

        # Now total TWD = 1000 + 50*40 = 3000 -> in USD = 3000 / 40 = 75.0
        stats_usd = self.client.get("/api/stats/spending").json()
        self.assertEqual(stats_usd["display_currency"], "USD")
        self.assertEqual(stats_usd["total_amount"], 75.0)
        self.assertEqual(stats_usd["unpriced_held_count"], 0)

    def test_missing_price_filter_and_currency_converted_price_sort(self) -> None:
        # 1) 1500 TWD -> 1500 TWD (with shelf location)
        self.client.post(
            "/api/records",
            json={"artist": "A", "title": "Rec TWD", "location": "A-1", "purchase_price": 1500, "purchase_currency": "TWD"},
        )
        # 2) 100 USD -> 3200 TWD (default USD=32, with shelf location)
        self.client.post(
            "/api/records",
            json={"artist": "B", "title": "Rec USD", "location": "A-2", "purchase_price": 100, "purchase_currency": "USD"},
        )
        # 3) 10000 JPY -> 2100 TWD (default JPY=0.21, unshelved!)
        self.client.post(
            "/api/records",
            json={"artist": "C", "title": "Rec JPY", "purchase_price": 10000, "purchase_currency": "JPY"},
        )
        # 4) Missing price (NULL) held, with shelf location
        self.client.post(
            "/api/records",
            json={"artist": "D", "title": "Rec Unpriced", "location": "B-1"},
        )
        # 5) Missing price (NULL) sold -> should be excluded from missing_price=true and missing_location=true
        self.client.post(
            "/api/records",
            json={"artist": "E", "title": "Rec Sold Unpriced", "is_sold": True},
        )

        # Spending summary reports 1 unpriced held record and 1 sold record
        stats = self.client.get("/api/stats/spending").json()
        self.assertEqual(stats["held_count"], 4)
        self.assertEqual(stats["priced_held_count"], 3)
        self.assertEqual(stats["unpriced_held_count"], 1)
        self.assertEqual(stats["sold_count"], 1)

        # One-click missing_price=true filter returns only held unpriced records (excludes sold)
        missing = self.client.get("/api/records", params={"missing_price": "true"}).json()
        self.assertEqual([r["title"] for r in missing], ["Rec Unpriced"])

        # One-click missing_location=true filter returns only held unshelved records (excludes sold)
        unshelved = self.client.get("/api/records", params={"missing_location": "true"}).json()
        self.assertEqual([r["title"] for r in unshelved], ["Rec JPY"])

        # One-click is_sold=true filter returns only sold records
        sold_list = self.client.get("/api/records", params={"is_sold": "true"}).json()
        self.assertEqual([r["title"] for r in sold_list], ["Rec Sold Unpriced"])

        # price_desc: USD (3200) > JPY (2100) > TWD (1500) > NULLs at bottom
        desc_titles = [
            r["title"] for r in self.client.get("/api/records", params={"sort": "price_desc"}).json()
        ]
        self.assertEqual(desc_titles[:3], ["Rec USD", "Rec JPY", "Rec TWD"])
        self.assertEqual(set(desc_titles[3:]), {"Rec Unpriced", "Rec Sold Unpriced"})

        # price_asc: TWD (1500) < JPY (2100) < USD (3200) < NULLs still at bottom
        asc_titles = [
            r["title"] for r in self.client.get("/api/records", params={"sort": "price_asc"}).json()
        ]
        self.assertEqual(asc_titles[:3], ["Rec TWD", "Rec JPY", "Rec USD"])
        self.assertEqual(set(asc_titles[3:]), {"Rec Unpriced", "Rec Sold Unpriced"})

        # Changing JPY rate to 0.5 makes 10000 JPY = 5000 TWD -> moves above 100 USD (3200 TWD)
        self.client.put(
            "/api/settings",
            json={
                "site_title": "Vinyl Archive",
                "theme": "hmv",
                "language": "zh-TW",
                "display_currency": "TWD",
                "exchange_rates": {"TWD": 1.0, "USD": 32.0, "JPY": 0.5, "EUR": 35.0, "GBP": 41.0},
            },
        )
        desc_after_fx = [
            r["title"] for r in self.client.get("/api/records", params={"sort": "price_desc"}).json()
        ]
        self.assertEqual(desc_after_fx[:3], ["Rec JPY", "Rec USD", "Rec TWD"])

    def test_reading_fields_search_and_artist_readings_suggestion(self) -> None:
        create_res = self.client.post(
            "/api/records",
            json={
                "artist": "坂本龍一",
                "artist_reading": "Sakamoto Ryuichi",
                "title": "千のナイフ",
                "title_reading": "Sen no Knife",
            },
        )
        self.assertEqual(create_res.status_code, 201)
        data = create_res.json()
        self.assertEqual(data["artist_reading"], "Sakamoto Ryuichi")
        self.assertEqual(data["title_reading"], "Sen no Knife")

        # Fuzzy search by artist_reading or title_reading matches the Kanji record
        for q in ("sakamoto", "sakamoto-ryuichi", "sennoknife"):
            res = self.client.get("/api/records", params={"q": q})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(len(res.json()), 1, f"Expected match for q={q}")
            self.assertEqual(res.json()[0]["artist"], "坂本龍一")

        # Suggestions include saved artist_readings mapping
        sugg = self.client.get("/api/records/suggestions").json()
        self.assertEqual(sugg["artist_readings"].get("坂本龍一"), "Sakamoto Ryuichi")

    def test_fuzzy_search_ignores_spaces_hyphens_and_dots(self) -> None:
        self.client.post("/api/records", json=self._sample_record_1())
        self.client.post("/api/records", json=self._sample_record_2())

        for query, expected_title in [
            ("milesdavis", "Kind of Blue"),
            ("Miles-Davis", "Kind of Blue"),
            ("Miles.Davis", "Kind of Blue"),
            ("cs8163", "Kind of Blue"),
            ("CS-8163", "Kind of Blue"),
            ("a1", "Kind of Blue"),
            ("A.1", "Kind of Blue"),
            ("ａ－１", "Kind of Blue"),
            ("freddiefreeloader", "Kind of Blue"),
            ("tojt24141", "First Love"),
            ("TOJT 24141", "First Love"),
            ("b3", "First Love"),
            ("utada.hikaru", "First Love"),
        ]:
            res = self.client.get("/api/records", params={"q": query})
            self.assertEqual(res.status_code, 200)
            items = res.json()
            self.assertEqual(len(items), 1, f"Expected 1 match for q={query!r}, got {items}")
            self.assertEqual(items[0]["title"], expected_title)

    def test_bulk_delete_records_endpoint(self) -> None:
        r1 = self.client.post("/api/records", json=self._sample_record_1()).json()
        r2 = self.client.post("/api/records", json=self._sample_record_2()).json()
        p3 = self._sample_record_1()
        p3["title"] = "Keep This Album"
        r3 = self.client.post("/api/records", json=p3).json()

        # Attach dummy local cover files for r1, r2, and r3
        cover1 = self.covers_dir / f"record_{r1['id']}.jpg"
        cover2 = self.covers_dir / f"record_{r2['id']}.jpg"
        cover3 = self.covers_dir / f"record_{r3['id']}.jpg"
        for idx, (rec, path) in enumerate([(r1, cover1), (r2, cover2), (r3, cover3)], start=1):
            path.write_bytes(b"fake-jpeg-" + str(idx).encode())
            with get_db(self.db_path) as conn:
                conn.execute(
                    "UPDATE records SET cover_path = ? WHERE id = ?",
                    (f"/covers/{path.name}", rec["id"]),
                )
                conn.commit()

        # Empty ids list must be rejected with 422
        empty_res = self.client.post("/api/records/bulk-delete", json={"ids": []})
        self.assertEqual(empty_res.status_code, 422)

        # Bulk delete r1 and r2 (with duplicate & non-existent id included)
        with patch("app.crud.COVERS_DIR", self.covers_dir):
            del_res = self.client.post(
                "/api/records/bulk-delete",
                json={"ids": [r1["id"], r2["id"], r1["id"], 99999]},
            )
        self.assertEqual(del_res.status_code, 200)
        body = del_res.json()
        self.assertEqual(body["deleted_count"], 2)

        # Only r3 should remain
        remaining = self.client.get("/api/records").json()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["id"], r3["id"])

        # Tracks for deleted records must be cascaded; cover files for r1/r2 removed, r3 preserved
        with get_db(self.db_path) as conn:
            rem_tracks_deleted = conn.execute(
                "SELECT COUNT(*) FROM tracks WHERE record_id IN (?, ?)",
                (r1["id"], r2["id"]),
            ).fetchone()[0]
            self.assertEqual(rem_tracks_deleted, 0)
        self.assertFalse(cover1.exists())
        self.assertFalse(cover2.exists())
        self.assertTrue(cover3.exists())


if __name__ == "__main__":
    unittest.main()
