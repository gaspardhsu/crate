"""Tests for Artist Aliases & Relations (Scheme B Discogs auto + Scheme A manual fallback)."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Iterator
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.database import get_db, init_db
from app.main import app, get_db_connection


class TestArtistAliasesAndRelations(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "vinyl.db"
        init_db(self.db_path)

        def override_get_db() -> Iterator[sqlite3.Connection]:
            with get_db(self.db_path) as conn:
                yield conn

        app.dependency_overrides[get_db_connection] = override_get_db
        self.client = TestClient(app)

        # Seed sample records
        self.ymo1 = self._create_record("Yellow Magic Orchestra", "Solid State Survivor", 1979)
        self.ymo2 = self._create_record("Yellow Magic Orchestra", "BGM", 1981)
        self.saka1 = self._create_record("Ryuichi Sakamoto", "Thousand Knives", 1978)
        self.eagles1 = self._create_record("Eagles", "Hotel California", 1976)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self._tmpdir.cleanup()

    def _create_record(self, artist: str, title: str, year: int) -> int:
        res = self.client.post(
            "/api/records",
            json={"artist": artist, "title": title, "year": year},
        )
        self.assertEqual(res.status_code, 201)
        return int(res.json()["id"])

    def test_manual_aliases_fuzzy_search_and_bidirectional_relations(self) -> None:
        # 1. Add manual aliases (Scheme A fallback)
        r1 = self.client.post(
            "/api/artists/aliases",
            json={"artist_name": "Yellow Magic Orchestra", "alias": "YMO"},
        )
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r1.json()["source"], "manual")
        ymo_alias_id = r1.json()["id"]

        r2 = self.client.post(
            "/api/artists/aliases",
            json={"artist_name": "Ryuichi Sakamoto", "alias": "坂本龍一"},
        )
        self.assertEqual(r2.status_code, 201)

        r3 = self.client.post(
            "/api/artists/aliases",
            json={"artist_name": "Eagles", "alias": "老鷹合唱團"},
        )
        self.assertEqual(r3.status_code, 201)

        # Fuzzy alias search (dots / hyphens / spaces ignored) always works by default
        res_ymo = self.client.get("/api/records", params={"q": "Y.M.O."})
        self.assertEqual(res_ymo.status_code, 200)
        self.assertEqual({r["title"] for r in res_ymo.json()}, {"Solid State Survivor", "BGM"})

        res_ymo_dash = self.client.get("/api/records", params={"q": "y - m - o"})
        self.assertEqual({r["title"] for r in res_ymo_dash.json()}, {"Solid State Survivor", "BGM"})

        res_saka = self.client.get("/api/records", params={"q": "坂本龍一"})
        self.assertEqual({r["title"] for r in res_saka.json()}, {"Thousand Knives"})

        res_eagles = self.client.get("/api/records", params={"q": "老鷹"})
        self.assertEqual({r["title"] for r in res_eagles.json()}, {"Hotel California"})

        # Suggestions include artist_aliases map for form autocomplete
        sugg = self.client.get("/api/records/suggestions").json()
        self.assertIn("YMO", sugg["artist_aliases"].get("Yellow Magic Orchestra", []))
        self.assertIn("坂本龍一", sugg["artist_aliases"].get("Ryuichi Sakamoto", []))

        # 2. Add manual band <-> member relation
        rel_res = self.client.post(
            "/api/artists/relations",
            json={
                "source_artist": "Yellow Magic Orchestra",
                "target_artist": "Ryuichi Sakamoto",
                "relation_type": "member",
            },
        )
        self.assertEqual(rel_res.status_code, 201)
        rel_id = rel_res.json()["id"]

        # Without include_related, searching 坂本龍一 returns only Sakamoto solo
        solo_only = self.client.get("/api/records", params={"q": "坂本龍一", "include_related": "false"}).json()
        self.assertEqual({r["title"] for r in solo_only}, {"Thousand Knives"})

        # With include_related=true, searching 坂本龍一 ALSO returns YMO albums
        with_rel = self.client.get("/api/records", params={"q": "坂本龍一", "include_related": "true"}).json()
        self.assertEqual(
            {r["title"] for r in with_rel},
            {"Thousand Knives", "Solid State Survivor", "BGM"},
        )

        # Reverse direction: searching Y.M.O. with include_related=true ALSO returns Ryuichi Sakamoto
        rev_rel = self.client.get("/api/records", params={"q": "Y.M.O.", "include_related": "true"}).json()
        self.assertEqual(
            {r["title"] for r in rev_rel},
            {"Thousand Knives", "Solid State Survivor", "BGM"},
        )

        # 3. Detail page related records endpoint
        related = self.client.get(f"/api/records/{self.ymo1}/related").json()
        self.assertIn("YMO", related["aliases"])
        self.assertIn("Ryuichi Sakamoto", related["related_artists"])
        by_title = {item["title"]: item["match_kind"] for item in related["related_records"]}
        self.assertEqual(by_title.get("Thousand Knives"), "related_artist")
        self.assertEqual(by_title.get("BGM"), "same_artist")
        self.assertNotIn("Solid State Survivor", by_title)

        # 4. Delete alias & relation cleanly
        self.assertEqual(self.client.delete(f"/api/artists/aliases/{ymo_alias_id}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/artists/relations/{rel_id}").status_code, 200)

        after_del = self.client.get("/api/records", params={"q": "Y.M.O."}).json()
        self.assertEqual(after_del, [])

    def test_discogs_sync_preserves_manual_and_auto_syncs_on_release(self) -> None:
        # Pre-seed a manual alias to verify Discogs sync NEVER overwrites source='manual'
        self.client.post(
            "/api/artists/aliases",
            json={"artist_name": "Yellow Magic Orchestra", "alias": "YMO"},
        )

        def fake_discogs_json(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            if path == "/database/search":
                q = (params or {}).get("q", "")
                if "Yellow Magic" in q:
                    return {"results": [{"id": 22061, "title": "Yellow Magic Orchestra"}]}
                if "Sakamoto" in q:
                    return {"results": [{"id": 5087, "title": "Ryuichi Sakamoto"}]}
                return {"results": []}
            if path == "/artists/22061":
                return {
                    "id": 22061,
                    "name": "Yellow Magic Orchestra",
                    "namevariations": ["Y.M.O.", "YMO", "イエロー・マジック・オーケストラ"],
                    "members": [
                        {"id": 5087, "name": "Ryuichi Sakamoto"},
                        {"id": 19132, "name": "Haruomi Hosono"},
                    ],
                }
            if path == "/artists/5087":
                return {
                    "id": 5087,
                    "name": "Ryuichi Sakamoto",
                    "namevariations": ["坂本龍一", "Sakamoto, Ryuichi"],
                    "groups": [{"id": 22061, "name": "Yellow Magic Orchestra"}],
                }
            if path == "/releases/99901":
                return {
                    "id": 99901,
                    "title": "Naughty Boys",
                    "year": 1983,
                    "artists": [{"id": 22061, "name": "Yellow Magic Orchestra"}],
                    "labels": [{"name": "Alfa", "catno": "YLR-28008"}],
                    "formats": [{"name": "Vinyl", "qty": "1", "descriptions": ["LP", "Album"]}],
                    "tracklist": [{"position": "A1", "title": "Kimi Ni, Mune Kyun.", "duration": "4:06"}],
                }
            raise AssertionError(f"Unexpected Discogs request: {path} {params}")

        with patch("app.discogs._request_discogs_json", side_effect=fake_discogs_json):
            # 1. Fetching a Discogs release auto-syncs artist aliases & members
            rel_detail = self.client.get("/api/discogs/releases/99901")
            self.assertEqual(rel_detail.status_code, 200)
            self.assertEqual(rel_detail.json()["discogs_artist_id"], 22061)

            graph = self.client.get("/api/artists/graph").json()
            alias_sources = {(a["artist_name"], a["alias"]): a["source"] for a in graph["aliases"]}
            # Manual "YMO" stays manual (not overwritten by Discogs)
            self.assertEqual(alias_sources[("Yellow Magic Orchestra", "YMO")], "manual")
            # Discogs Japanese namevariation was added as discogs
            self.assertEqual(
                alias_sources[("Yellow Magic Orchestra", "イエロー・マジック・オーケストラ")],
                "discogs",
            )
            # Member link was added
            rel_pairs = {(r["source_artist"], r["target_artist"]) for r in graph["relations"]}
            self.assertIn(("Yellow Magic Orchestra", "Ryuichi Sakamoto"), rel_pairs)

            # 2. Sync all artists in collection (tolerates artists not found on Discogs)
            sync_res = self.client.post("/api/artists/sync-discogs", json={"sync_all": True})
            self.assertEqual(sync_res.status_code, 200)
            body = sync_res.json()
            self.assertIn("Ryuichi Sakamoto", body["synced_artists"])
            self.assertIn("Eagles", body["failed_artists"])
            self.assertGreaterEqual(body["aliases_added"], 1)

            # Verify Sakamoto Japanese alias from Discogs now resolves search + relation
            hits = self.client.get("/api/records", params={"q": "坂本龍一", "include_related": "true"}).json()
            self.assertEqual(
                {r["title"] for r in hits},
                {"Thousand Knives", "Solid State Survivor", "BGM"},
            )

    def test_discogs_token_settings_and_auto_sync_toggle(self) -> None:
        token_file = Path(self._tmpdir.name) / "discogs_token.json"
        with patch("app.discogs.DISCOGS_TOKEN_FILE", token_file), patch.dict(
            "os.environ", {"DISCOGS_TOKEN": ""}, clear=False
        ), patch("app.discogs.load_dotenv"):
            # Initially unset
            st0 = self.client.get("/api/discogs/token-status").json()
            self.assertFalse(st0["configured"])
            self.assertEqual(st0["source"], "none")

            # Save token via Settings endpoint
            put_res = self.client.put("/api/discogs/token", json={"token": "MySecretDiscogsToken9999"})
            self.assertEqual(put_res.status_code, 200)
            st1 = put_res.json()
            self.assertTrue(st1["configured"])
            self.assertEqual(st1["source"], "settings")
            self.assertEqual(st1["token_preview"], "MySe...9999")
            self.assertNotIn("MySecretDiscogsToken9999", str(st1))
            self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)

            # Clear token
            del_res = self.client.delete("/api/discogs/token")
            self.assertEqual(del_res.status_code, 200)
            self.assertFalse(del_res.json()["configured"])

        # Verify auto_sync_artist_relations=False skips automatic Discogs artist graph sync on release lookup
        set_res = self.client.put(
            "/api/settings",
            json={
                "site_title": "Vinyl Archive",
                "theme": "hmv",
                "language": "zh-TW",
                "display_currency": "TWD",
                "exchange_rates": {"TWD": 1, "USD": 32, "JPY": 0.21, "EUR": 35, "GBP": 41},
                "auto_sync_artist_relations": False,
            },
        )
        self.assertEqual(set_res.status_code, 200)
        self.assertFalse(set_res.json()["auto_sync_artist_relations"])

        def fake_release_only(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            if path == "/releases/88801":
                return {
                    "id": 88801,
                    "title": "Technodelic",
                    "year": 1981,
                    "artists": [{"id": 22061, "name": "Yellow Magic Orchestra"}],
                    "labels": [{"name": "Alfa", "catno": "ALR-28030"}],
                    "formats": [{"name": "Vinyl", "qty": "1", "descriptions": ["LP"]}],
                    "tracklist": [],
                }
            raise AssertionError(f"Auto-sync should not have called: {path}")

        with patch("app.discogs._request_discogs_json", side_effect=fake_release_only):
            r = self.client.get("/api/discogs/releases/88801")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["title"], "Technodelic")

    def test_unsynced_artist_tracking_and_rate_limit_retry_after(self) -> None:
        from app.discogs import DiscogsAPIError

        self._create_record("Dire Straits", "Brothers in Arms", 1985)
        self._create_record("Eagles", "Hotel California", 1976)

        g0 = self.client.get("/api/artists/graph").json()
        self.assertIn("Dire Straits", g0["unsynced_artists"])
        self.assertIn("Eagles", g0["unsynced_artists"])

        # Sync Dire Straits once -> removed from unsynced_artists even if Discogs returns 0 aliases
        def fake_dire_straits(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            if path == "/database/search":
                return {"results": [{"id": 1001, "title": "Dire Straits"}]}
            if path == "/artists/1001":
                return {"id": 1001, "name": "Dire Straits", "namevariations": [], "members": []}
            raise AssertionError(f"Unexpected call: {path}")

        with patch("app.discogs._request_discogs_json", side_effect=fake_dire_straits):
            sync_res = self.client.post(
                "/api/artists/sync-discogs",
                json={"artist_name": "Dire Straits", "sync_all": False},
            )
            self.assertEqual(sync_res.status_code, 200)

        g1 = self.client.get("/api/artists/graph").json()
        self.assertNotIn("Dire Straits", g1["unsynced_artists"])
        self.assertIn("Eagles", g1["unsynced_artists"])

        # 429 rate-limit error exposes Retry-After header and does NOT mark artist as synced
        with patch(
            "app.discogs._request_discogs_json",
            side_effect=DiscogsAPIError(429, "Rate limited", retry_after=45),
        ):
            rl_res = self.client.post(
                "/api/artists/sync-discogs",
                json={"artist_name": "Eagles", "sync_all": False},
            )
            self.assertEqual(rl_res.status_code, 429)
            self.assertEqual(rl_res.headers.get("retry-after"), "45")

        g2 = self.client.get("/api/artists/graph").json()
        self.assertIn("Eagles", g2["unsynced_artists"])


if __name__ == "__main__":
    unittest.main()
