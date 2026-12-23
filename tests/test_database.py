"""Unit tests for Phase 1: database initialization, schema, indexes, and cascade delete."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from app.database import get_db, init_db, normalize_search_text


class TestDatabaseLayer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "test_vinyl.db"
        init_db(self.db_path)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_tables_columns_and_indexes_exist(self) -> None:
        with get_db(self.db_path) as conn:
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            self.assertIn("records", tables)
            self.assertIn("tracks", tables)

            record_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(records)").fetchall()
            }
            expected_record_cols = {
                "id",
                "artist",
                "artist_reading",
                "title",
                "title_reading",
                "year",
                "disc_count",
                "format",
                "label",
                "catalog_no",
                "barcode",
                "country",
                "edition",
                "location",
                "cover_path",
                "media_condition",
                "sleeve_condition",
                "is_sold",
                "purchase_date",
                "purchase_price",
                "purchase_currency",
                "purchase_platform",
                "discogs_release_id",
                "notes",
                "created_at",
                "updated_at",
            }
            self.assertEqual(record_cols, expected_record_cols)

            track_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(tracks)").fetchall()
            }
            self.assertEqual(
                track_cols,
                {"id", "record_id", "disc_no", "position", "title", "duration"},
            )

            indexes = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            expected_indexes = {
                "idx_records_artist",
                "idx_records_catalog_no",
                "idx_records_barcode",
                "idx_records_location",
                "idx_tracks_record_id",
            }
            self.assertTrue(expected_indexes.issubset(indexes))

    def test_foreign_keys_enabled_and_on_delete_cascade(self) -> None:
        with get_db(self.db_path) as conn:
            fk_status = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
            self.assertEqual(fk_status, 1)

            cursor = conn.execute(
                """
                INSERT INTO records (artist, title, year, disc_count, location)
                VALUES (?, ?, ?, ?, ?)
                """,
                ("Miles Davis", "Kind of Blue", 1959, 1, "A-2"),
            )
            record_id = cursor.lastrowid

            conn.executemany(
                """
                INSERT INTO tracks (record_id, disc_no, position, title, duration)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (record_id, 1, "A1", "So What", "9:22"),
                    (record_id, 1, "A2", "Freddie Freeloader", "9:46"),
                ],
            )
            conn.commit()

            track_count_before = conn.execute(
                "SELECT COUNT(*) FROM tracks WHERE record_id = ?", (record_id,)
            ).fetchone()[0]
            self.assertEqual(track_count_before, 2)

            conn.execute("DELETE FROM records WHERE id = ?", (record_id,))
            conn.commit()

            track_count_after = conn.execute(
                "SELECT COUNT(*) FROM tracks WHERE record_id = ?", (record_id,)
            ).fetchone()[0]
            self.assertEqual(track_count_after, 0)

    def test_migration_adds_is_sold_to_legacy_db(self) -> None:
        legacy_db = Path(self._tmpdir.name) / "legacy.db"
        with get_db(legacy_db) as conn:
            conn.execute(
                """
                CREATE TABLE records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    artist TEXT NOT NULL,
                    title TEXT NOT NULL,
                    catalog_no TEXT,
                    barcode TEXT,
                    location TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
                """
            )
            conn.execute(
                "INSERT INTO records (artist, title, location) VALUES (?, ?, ?)",
                ("Bill Evans", "Waltz for Debby", "A-1"),
            )
            conn.commit()

        init_db(legacy_db)
        with get_db(legacy_db) as conn:
            row = conn.execute(
                "SELECT artist, location, is_sold FROM records WHERE artist = ?",
                ("Bill Evans",),
            ).fetchone()
            self.assertEqual(row["location"], "A-1")
            self.assertEqual(row["is_sold"], 0)

    def test_normalize_search_text_ignores_format_differences(self) -> None:
        self.assertEqual(normalize_search_text("ALR-6022"), "alr6022")
        self.assertEqual(normalize_search_text("ALR 6022"), "alr6022")
        self.assertEqual(normalize_search_text("alr.6022"), "alr6022")
        self.assertEqual(normalize_search_text("Y.M.O."), "ymo")
        self.assertEqual(normalize_search_text("Y M O"), "ymo")
        self.assertEqual(normalize_search_text("ａ－２"), "a2")
        self.assertEqual(normalize_search_text("Don't Stop Believin'"), "dontstopbelievin")
        self.assertEqual(normalize_search_text("坂本・龍一"), "坂本龍一")
        self.assertEqual(normalize_search_text("坂本 龍一"), "坂本龍一")


if __name__ == "__main__":
    unittest.main()
