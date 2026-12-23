"""SQLite database connection management and schema initialization."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
from typing import Iterator, Optional, Union
import unicodedata

from app.paths import (
    BASE_DIR,
    COVERS_DIR,
    DATA_DIR,
    DB_PATH,
    ENV_PATH,
    IS_FROZEN,
    RESOURCE_DIR,
    STATIC_DIR,
    USER_DATA_ROOT,
)

_FUZZY_STRIP_RE = re.compile(r"[\s\-–—.·・_/'’\"`,&()\[\]{}:;+]+")


def normalize_search_text(value: Optional[str]) -> str:
    """Normalize text for fuzzy matching by folding width/case and stripping punctuation."""
    if not value:
        return ""
    folded = unicodedata.normalize("NFKC", str(value)).lower()
    return _FUZZY_STRIP_RE.sub("", folded)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS records (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    artist              TEXT    NOT NULL,
    artist_reading      TEXT,
    title               TEXT    NOT NULL,
    title_reading       TEXT,
    year                INTEGER,
    disc_count          INTEGER DEFAULT 1,
    format              TEXT,
    label               TEXT,
    catalog_no          TEXT,
    barcode             TEXT,
    country             TEXT,
    edition             TEXT,
    location            TEXT,
    cover_path          TEXT,
    media_condition     TEXT,
    sleeve_condition    TEXT,
    is_sold             INTEGER NOT NULL DEFAULT 0,
    purchase_date       TEXT,
    purchase_price      REAL,
    purchase_currency   TEXT    DEFAULT 'TWD',
    purchase_platform   TEXT,
    discogs_release_id  INTEGER,
    notes               TEXT,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tracks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id   INTEGER NOT NULL,
    disc_no     INTEGER DEFAULT 1,
    position    TEXT    NOT NULL,
    title       TEXT    NOT NULL,
    duration    TEXT,
    FOREIGN KEY (record_id) REFERENCES records(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS app_settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS artist_aliases (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    artist_name TEXT    NOT NULL,
    alias       TEXT    NOT NULL,
    source      TEXT    NOT NULL DEFAULT 'manual',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(artist_name, alias)
);

CREATE TABLE IF NOT EXISTS artist_relations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_artist   TEXT    NOT NULL,
    target_artist   TEXT    NOT NULL,
    relation_type   TEXT    NOT NULL DEFAULT 'member',
    source          TEXT    NOT NULL DEFAULT 'manual',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(source_artist, target_artist, relation_type)
);

CREATE INDEX IF NOT EXISTS idx_records_artist ON records(artist);
CREATE INDEX IF NOT EXISTS idx_records_catalog_no ON records(catalog_no);
CREATE INDEX IF NOT EXISTS idx_records_barcode ON records(barcode);
CREATE INDEX IF NOT EXISTS idx_records_location ON records(location);
CREATE INDEX IF NOT EXISTS idx_tracks_record_id ON tracks(record_id);
CREATE INDEX IF NOT EXISTS idx_artist_aliases_artist ON artist_aliases(artist_name);
CREATE INDEX IF NOT EXISTS idx_artist_aliases_alias ON artist_aliases(alias);
CREATE INDEX IF NOT EXISTS idx_artist_relations_source ON artist_relations(source_artist);
CREATE INDEX IF NOT EXISTS idx_artist_relations_target ON artist_relations(target_artist);
"""


def _resolve_db_path(db_path: Union[Path, str, None] = None) -> Path:
    return Path(db_path) if db_path is not None else DB_PATH


def get_connection(db_path: Union[Path, str, None] = None) -> sqlite3.Connection:
    """Create a SQLite connection with Row factory and Foreign Keys enabled."""
    target_path = _resolve_db_path(db_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(
        str(target_path),
        timeout=30.0,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.create_function("NORM_TEXT", 1, normalize_search_text)
    return conn


@contextmanager
def get_db(db_path: Union[Path, str, None] = None) -> Iterator[sqlite3.Connection]:
    """Context manager that yields a configured SQLite connection and closes it."""
    conn = get_connection(db_path)
    try:
        yield conn
    finally:
        conn.close()


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """Apply lightweight, idempotent schema migrations for existing SQLite databases."""
    columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(records)").fetchall()
    }
    if "is_sold" not in columns:
        conn.execute(
            "ALTER TABLE records ADD COLUMN is_sold INTEGER NOT NULL DEFAULT 0;"
        )
    if "artist_reading" not in columns:
        conn.execute("ALTER TABLE records ADD COLUMN artist_reading TEXT;")
    if "title_reading" not in columns:
        conn.execute("ALTER TABLE records ADD COLUMN title_reading TEXT;")


def init_db(db_path: Union[Path, str, None] = None) -> Path:
    """Initialize SQLite tables and indexes if they do not already exist."""
    target_path = _resolve_db_path(db_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path is None:
        COVERS_DIR.mkdir(parents=True, exist_ok=True)

    with get_db(target_path) as conn:
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
        except sqlite3.DatabaseError:
            # Some virtual filesystems may not support WAL; fall back safely
            pass
        conn.executescript(SCHEMA_SQL)
        _apply_migrations(conn)
        conn.commit()

    return target_path


if __name__ == "__main__":
    initialized_path = init_db()
    print(f"Database initialized at: {initialized_path}")
