"""CRUD operations for vinyl records and tracks in SQLite."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any, Optional

from app.database import COVERS_DIR, normalize_search_text
from app.schemas import (
    DEFAULT_EXCHANGE_RATES,
    SUPPORTED_COLOR_MODES,
    SUPPORTED_CURRENCIES,
    SUPPORTED_LANGUAGES,
    SUPPORTED_THEMES,
    AppSettingsUpdate,
    ArtistAliasCreate,
    ArtistRelationCreate,
    RecordCreate,
    RecordUpdate,
    TrackCreate,
)

ALLOWED_SORTS: dict[str, str] = {
    "created_desc": "r.created_at DESC, r.id DESC",
    "created_asc": "r.created_at ASC, r.id ASC",
    "updated_desc": "r.updated_at DESC, r.id DESC",
    "artist_asc": "r.artist COLLATE NOCASE ASC, r.year ASC, r.title COLLATE NOCASE ASC",
    "artist": "r.artist COLLATE NOCASE ASC, r.year ASC, r.title COLLATE NOCASE ASC",
    "artist_desc": "r.artist COLLATE NOCASE DESC, r.title COLLATE NOCASE DESC",
    "title_asc": "r.title COLLATE NOCASE ASC",
    "title": "r.title COLLATE NOCASE ASC",
    "title_desc": "r.title COLLATE NOCASE DESC",
    "year_desc": "r.year IS NULL, r.year DESC, r.artist COLLATE NOCASE ASC",
    "year_asc": "r.year IS NULL, r.year ASC, r.artist COLLATE NOCASE ASC",
    "year": "r.year IS NULL, r.year ASC, r.artist COLLATE NOCASE ASC",
    "location_asc": "CASE WHEN r.is_sold = 1 THEN 1 ELSE r.location IS NULL END, r.location COLLATE NOCASE ASC, r.artist COLLATE NOCASE ASC",
    "location": "CASE WHEN r.is_sold = 1 THEN 1 ELSE r.location IS NULL END, r.location COLLATE NOCASE ASC, r.artist COLLATE NOCASE ASC",
    "location_desc": "CASE WHEN r.is_sold = 1 THEN 1 ELSE r.location IS NULL END, r.location COLLATE NOCASE DESC, r.artist COLLATE NOCASE ASC",
    "purchase_date_desc": "r.purchase_date IS NULL, r.purchase_date DESC, r.id DESC",
    "purchase_date_asc": "r.purchase_date IS NULL, r.purchase_date ASC, r.id ASC",
}


def _serialize_record_row(row: sqlite3.Row) -> dict[str, Any]:
    record = dict(row)
    is_sold = bool(record.get("is_sold", 0))
    record["is_sold"] = is_sold
    if is_sold:
        record["location"] = None
    return record


def list_records(
    conn: sqlite3.Connection,
    *,
    q: Optional[str] = None,
    include_related: bool = False,
    country: Optional[str] = None,
    year: Optional[int] = None,
    media_condition: Optional[str] = None,
    purchase_platform: Optional[str] = None,
    is_sold: Optional[bool] = None,
    missing_price: Optional[bool] = None,
    missing_location: Optional[bool] = None,
    sort: str = "created_desc",
) -> list[dict[str, Any]]:
    """Query records with optional keyword search, alias/relation expansion, filters, and sorting."""
    where_clauses: list[str] = []
    params: list[Any] = []

    if q and q.strip():
        raw_q = q.strip()
        norm_q = normalize_search_text(raw_q)
        if norm_q:
            norm_pattern = f"%{norm_q}%"
            expanded_artist_norms = _expand_artist_search_terms(
                conn,
                norm_q,
                include_related=include_related,
            )
            extra_artist_clause = ""
            extra_artist_params: list[Any] = []
            if expanded_artist_norms:
                placeholders = ", ".join("?" for _ in expanded_artist_norms)
                extra_artist_clause = f" OR NORM_TEXT(r.artist) IN ({placeholders})"
                extra_artist_params = sorted(expanded_artist_norms)

            where_clauses.append(
                f"""
                (
                    NORM_TEXT(r.artist) LIKE ?
                    OR NORM_TEXT(r.artist_reading) LIKE ?
                    OR NORM_TEXT(r.title) LIKE ?
                    OR NORM_TEXT(r.title_reading) LIKE ?
                    OR NORM_TEXT(r.label) LIKE ?
                    OR NORM_TEXT(r.catalog_no) LIKE ?
                    OR NORM_TEXT(r.barcode) LIKE ?
                    OR (r.is_sold = 0 AND NORM_TEXT(r.location) LIKE ?)
                    OR EXISTS (
                        SELECT 1 FROM tracks t
                        WHERE t.record_id = r.id AND NORM_TEXT(t.title) LIKE ?
                    )
                    {extra_artist_clause}
                )
                """
            )
            params.extend([norm_pattern] * 9)
            params.extend(extra_artist_params)
        else:
            raw_pattern = f"%{raw_q}%"
            where_clauses.append(
                """
                (
                    r.artist LIKE ?
                    OR r.artist_reading LIKE ?
                    OR r.title LIKE ?
                    OR r.title_reading LIKE ?
                    OR r.label LIKE ?
                    OR r.catalog_no LIKE ?
                    OR r.barcode LIKE ?
                    OR (r.is_sold = 0 AND r.location LIKE ?)
                    OR EXISTS (
                        SELECT 1 FROM tracks t
                        WHERE t.record_id = r.id AND t.title LIKE ?
                    )
                )
                """
            )
            params.extend([raw_pattern] * 9)

    if country and country.strip():
        where_clauses.append("r.country = ?")
        params.append(country.strip())

    if year is not None:
        where_clauses.append("r.year = ?")
        params.append(year)

    if media_condition and media_condition.strip():
        where_clauses.append("r.media_condition = ?")
        params.append(media_condition.strip())

    if purchase_platform and purchase_platform.strip():
        where_clauses.append("r.purchase_platform = ?")
        params.append(purchase_platform.strip())

    if is_sold is True:
        where_clauses.append("r.is_sold = 1")
    elif is_sold is False:
        where_clauses.append("r.is_sold = 0")

    if missing_price is True:
        where_clauses.append("r.purchase_price IS NULL AND r.is_sold = 0")
    elif missing_price is False:
        where_clauses.append("r.purchase_price IS NOT NULL")

    if missing_location is True:
        where_clauses.append("(r.location IS NULL OR TRIM(r.location) = '') AND r.is_sold = 0")
    elif missing_location is False:
        where_clauses.append("r.location IS NOT NULL AND TRIM(r.location) != ''")

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    if sort in ("price_desc", "price_asc"):
        rates = get_app_settings(conn)["exchange_rates"]
        direction = "DESC" if sort == "price_desc" else "ASC"
        price_expr = """
            CASE UPPER(COALESCE(NULLIF(TRIM(r.purchase_currency), ''), 'TWD'))
                WHEN 'USD' THEN r.purchase_price * ?
                WHEN 'JPY' THEN r.purchase_price * ?
                WHEN 'EUR' THEN r.purchase_price * ?
                WHEN 'GBP' THEN r.purchase_price * ?
                ELSE r.purchase_price
            END
        """
        order_by_sql = f"r.purchase_price IS NULL ASC, ({price_expr}) {direction}, r.id DESC"
        order_params: list[Any] = [
            float(rates.get("USD", DEFAULT_EXCHANGE_RATES["USD"])),
            float(rates.get("JPY", DEFAULT_EXCHANGE_RATES["JPY"])),
            float(rates.get("EUR", DEFAULT_EXCHANGE_RATES["EUR"])),
            float(rates.get("GBP", DEFAULT_EXCHANGE_RATES["GBP"])),
        ]
    else:
        order_by_sql = ALLOWED_SORTS.get(sort, ALLOWED_SORTS["created_desc"])
        order_params = []

    sql = f"""
        SELECT
            r.*,
            (SELECT COUNT(*) FROM tracks t WHERE t.record_id = r.id) AS track_count
        FROM records r
        {where_sql}
        ORDER BY {order_by_sql}
    """
    rows = conn.execute(sql, params + order_params).fetchall()
    return [_serialize_record_row(row) for row in rows]


def get_filter_options(conn: sqlite3.Connection) -> dict[str, list[Any]]:
    """Return distinct values for dropdown filters."""
    countries = [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT country
            FROM records
            WHERE country IS NOT NULL AND TRIM(country) != ''
            ORDER BY country COLLATE NOCASE ASC
            """
        ).fetchall()
    ]
    years = [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT year
            FROM records
            WHERE year IS NOT NULL
            ORDER BY year DESC
            """
        ).fetchall()
    ]
    platforms = [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT purchase_platform
            FROM records
            WHERE purchase_platform IS NOT NULL AND TRIM(purchase_platform) != ''
            ORDER BY purchase_platform COLLATE NOCASE ASC
            """
        ).fetchall()
    ]
    media_conditions = [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT media_condition
            FROM records
            WHERE media_condition IS NOT NULL AND TRIM(media_condition) != ''
            ORDER BY media_condition COLLATE NOCASE ASC
            """
        ).fetchall()
    ]
    return {
        "countries": countries,
        "years": years,
        "platforms": platforms,
        "media_conditions": media_conditions,
    }


def _distinct_text_values(
    conn: sqlite3.Connection,
    column: str,
    extra_where: str = "",
) -> list[str]:
    where_clause = f"WHERE {column} IS NOT NULL AND TRIM({column}) != ''"
    if extra_where:
        where_clause += f" AND {extra_where}"
    rows = conn.execute(
        f"""
        SELECT DISTINCT {column}
        FROM records
        {where_clause}
        ORDER BY {column} COLLATE NOCASE ASC
        """
    ).fetchall()
    return [row[0] for row in rows]


def get_field_suggestions(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Return distinct existing database values for form autocomplete fields."""
    conditions_rows = conn.execute(
        """
        SELECT DISTINCT cond FROM (
            SELECT media_condition AS cond FROM records
            WHERE media_condition IS NOT NULL AND TRIM(media_condition) != ''
            UNION
            SELECT sleeve_condition AS cond FROM records
            WHERE sleeve_condition IS NOT NULL AND TRIM(sleeve_condition) != ''
        )
        ORDER BY cond COLLATE NOCASE ASC
        """
    ).fetchall()
    reading_rows = conn.execute(
        """
        SELECT artist, artist_reading
        FROM records
        WHERE artist_reading IS NOT NULL AND TRIM(artist_reading) != ''
        ORDER BY updated_at DESC, id DESC
        """
    ).fetchall()
    artist_readings: dict[str, str] = {}
    for row in reading_rows:
        artist_name = row["artist"]
        if artist_name not in artist_readings:
            artist_readings[artist_name] = row["artist_reading"]

    artists = _distinct_text_values(conn, "artist")
    alias_clusters, display_by_norm = _build_alias_clusters(conn)
    artist_aliases_map: dict[str, list[str]] = {}
    for artist_name in artists:
        a_norm = normalize_search_text(artist_name)
        cluster = alias_clusters.get(a_norm, set())
        others = [
            disp
            for m_norm in cluster
            if m_norm != a_norm
            for disp in display_by_norm.get(m_norm, [])
            if normalize_search_text(disp) != a_norm
        ]
        if others:
            # Preserve insertion order and deduplicate case-insensitively
            deduped: list[str] = []
            seen: set[str] = set()
            for item in others:
                key = item.lower()
                if key not in seen:
                    seen.add(key)
                    deduped.append(item)
            artist_aliases_map[artist_name] = deduped

    return {
        "artists": artists,
        "artist_readings": artist_readings,
        "artist_aliases": artist_aliases_map,
        "labels": _distinct_text_values(conn, "label"),
        "countries": _distinct_text_values(conn, "country"),
        "locations": _distinct_text_values(conn, "location", "is_sold = 0"),
        "formats": _distinct_text_values(conn, "format"),
        "editions": _distinct_text_values(conn, "edition"),
        "platforms": _distinct_text_values(conn, "purchase_platform"),
        "conditions": [row[0] for row in conditions_rows],
    }


def get_record(conn: sqlite3.Connection, record_id: int) -> Optional[dict[str, Any]]:
    """Fetch a single record together with its sorted tracks."""
    record_row = conn.execute(
        "SELECT * FROM records WHERE id = ?",
        (record_id,),
    ).fetchone()
    if record_row is None:
        return None

    track_rows = conn.execute(
        """
        SELECT id, record_id, disc_no, position, title, duration
        FROM tracks
        WHERE record_id = ?
        ORDER BY disc_no ASC, id ASC
        """,
        (record_id,),
    ).fetchall()

    record_dict = _serialize_record_row(record_row)
    record_dict["tracks"] = [dict(row) for row in track_rows]
    return record_dict


def _insert_tracks(
    conn: sqlite3.Connection,
    record_id: int,
    tracks: list[TrackCreate],
) -> None:
    if not tracks:
        return
    conn.executemany(
        """
        INSERT INTO tracks (record_id, disc_no, position, title, duration)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            (record_id, track.disc_no, track.position, track.title, track.duration)
            for track in tracks
        ],
    )


def create_record(conn: sqlite3.Connection, data: RecordCreate) -> dict[str, Any]:
    """Insert a record and its tracks within a single transaction."""
    effective_location = None if data.is_sold else data.location
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO records (
                artist,
                artist_reading,
                title,
                title_reading,
                year,
                disc_count,
                format,
                label,
                catalog_no,
                barcode,
                country,
                edition,
                location,
                cover_path,
                media_condition,
                sleeve_condition,
                is_sold,
                purchase_date,
                purchase_price,
                purchase_currency,
                purchase_platform,
                discogs_release_id,
                notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data.artist,
                data.artist_reading,
                data.title,
                data.title_reading,
                data.year,
                data.disc_count,
                data.format,
                data.label,
                data.catalog_no,
                data.barcode,
                data.country,
                data.edition,
                effective_location,
                data.cover_path,
                data.media_condition,
                data.sleeve_condition,
                1 if data.is_sold else 0,
                data.purchase_date,
                data.purchase_price,
                data.purchase_currency or "TWD",
                data.purchase_platform,
                data.discogs_release_id,
                data.notes,
            ),
        )
        record_id = int(cursor.lastrowid)
        _insert_tracks(conn, record_id, data.tracks)

    created = get_record(conn, record_id)
    assert created is not None
    return created


def update_record(
    conn: sqlite3.Connection,
    record_id: int,
    data: RecordUpdate,
) -> Optional[dict[str, Any]]:
    """Update a record and optionally replace its tracks within a single transaction."""
    existing = conn.execute(
        "SELECT id FROM records WHERE id = ?",
        (record_id,),
    ).fetchone()
    if existing is None:
        return None

    effective_location = None if data.is_sold else data.location
    with conn:
        conn.execute(
            """
            UPDATE records
            SET
                artist = ?,
                artist_reading = ?,
                title = ?,
                title_reading = ?,
                year = ?,
                disc_count = ?,
                format = ?,
                label = ?,
                catalog_no = ?,
                barcode = ?,
                country = ?,
                edition = ?,
                location = ?,
                cover_path = ?,
                media_condition = ?,
                sleeve_condition = ?,
                is_sold = ?,
                purchase_date = ?,
                purchase_price = ?,
                purchase_currency = ?,
                purchase_platform = ?,
                discogs_release_id = ?,
                notes = ?,
                updated_at = datetime('now')
            WHERE id = ?
            """,
            (
                data.artist,
                data.artist_reading,
                data.title,
                data.title_reading,
                data.year,
                data.disc_count,
                data.format,
                data.label,
                data.catalog_no,
                data.barcode,
                data.country,
                data.edition,
                effective_location,
                data.cover_path,
                data.media_condition,
                data.sleeve_condition,
                1 if data.is_sold else 0,
                data.purchase_date,
                data.purchase_price,
                data.purchase_currency or "TWD",
                data.purchase_platform,
                data.discogs_release_id,
                data.notes,
                record_id,
            ),
        )
        if data.tracks is not None:
            conn.execute("DELETE FROM tracks WHERE record_id = ?", (record_id,))
            _insert_tracks(conn, record_id, data.tracks)

    return get_record(conn, record_id)


def update_cover_path(
    conn: sqlite3.Connection,
    record_id: int,
    cover_path: Optional[str],
) -> Optional[dict[str, Any]]:
    """Update only the cover_path of a record."""
    with conn:
        cursor = conn.execute(
            """
            UPDATE records
            SET cover_path = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (cover_path, record_id),
        )
    if cursor.rowcount == 0:
        return None
    return get_record(conn, record_id)


def _remove_local_cover(cover_path: Optional[str], covers_dir: Path) -> None:
    if not cover_path or not cover_path.startswith("/covers/"):
        return
    filename = cover_path.removeprefix("/covers/")
    if not filename or "/" in filename or "\\" in filename:
        return
    base_dir = covers_dir.resolve()
    target_file = (base_dir / filename).resolve()
    if target_file.parent == base_dir and target_file.is_file():
        target_file.unlink()


def delete_record(
    conn: sqlite3.Connection,
    record_id: int,
    covers_dir: Optional[Path] = None,
) -> bool:
    """Delete a record (cascading tracks) and remove its local cover image if present."""
    row = conn.execute(
        "SELECT cover_path FROM records WHERE id = ?",
        (record_id,),
    ).fetchone()
    if row is None:
        return False

    cover_path: Optional[str] = row["cover_path"]
    with conn:
        conn.execute("DELETE FROM records WHERE id = ?", (record_id,))

    _remove_local_cover(cover_path, covers_dir or COVERS_DIR)
    return True


def delete_records_bulk(
    conn: sqlite3.Connection,
    record_ids: list[int],
    covers_dir: Optional[Path] = None,
) -> int:
    """Delete multiple records (cascading tracks) and remove their local cover files."""
    unique_ids = sorted({int(rid) for rid in record_ids if int(rid) > 0})
    if not unique_ids:
        return 0

    placeholders = ", ".join("?" for _ in unique_ids)
    rows = conn.execute(
        f"SELECT id, cover_path FROM records WHERE id IN ({placeholders})",
        unique_ids,
    ).fetchall()
    if not rows:
        return 0

    cover_paths = [row["cover_path"] for row in rows if row["cover_path"]]
    with conn:
        cursor = conn.execute(
            f"DELETE FROM records WHERE id IN ({placeholders})",
            unique_ids,
        )
        deleted_count = int(cursor.rowcount)

    target_covers_dir = covers_dir or COVERS_DIR
    for cover_path in cover_paths:
        _remove_local_cover(cover_path, target_covers_dir)

    return deleted_count


def get_app_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Read application settings from app_settings table with safe defaults."""
    rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    stored = {row["key"]: row["value"] for row in rows}

    site_title = stored.get("site_title") or "Crate"
    theme = (stored.get("theme") or "hmv").lower()
    if theme not in SUPPORTED_THEMES:
        theme = "hmv"
    color_mode = (stored.get("color_mode") or "light").lower()
    if color_mode not in SUPPORTED_COLOR_MODES:
        color_mode = "light"
    language = stored.get("language") or "zh-TW"
    if language not in SUPPORTED_LANGUAGES:
        language = "zh-TW"
    display_currency = (stored.get("display_currency") or "TWD").upper()
    if display_currency not in SUPPORTED_CURRENCIES:
        display_currency = "TWD"

    rates = dict(DEFAULT_EXCHANGE_RATES)
    raw_rates = stored.get("exchange_rates")
    if raw_rates:
        try:
            parsed = json.loads(raw_rates)
            if isinstance(parsed, dict):
                for code, val in parsed.items():
                    upper_code = str(code).upper()
                    if upper_code in SUPPORTED_CURRENCIES and float(val) > 0:
                        rates[upper_code] = float(val)
        except (ValueError, TypeError):
            pass
    rates["TWD"] = 1.0

    raw_auto_sync = stored.get("auto_sync_artist_relations")
    if raw_auto_sync is None:
        auto_sync = True
    else:
        auto_sync = str(raw_auto_sync).strip().lower() not in ("0", "false", "no", "off")

    return {
        "site_title": site_title,
        "theme": theme,
        "color_mode": color_mode,
        "language": language,
        "display_currency": display_currency,
        "exchange_rates": rates,
        "rates_updated_at": stored.get("rates_updated_at") or None,
        "auto_sync_artist_relations": auto_sync,
    }


def update_app_settings(
    conn: sqlite3.Connection,
    data: AppSettingsUpdate,
    *,
    rates_updated_at: Optional[str] = None,
) -> dict[str, Any]:
    """Persist application settings inside a single transaction."""
    items = [
        ("site_title", data.site_title),
        ("theme", data.theme),
        ("language", data.language),
        ("display_currency", data.display_currency),
        ("exchange_rates", json.dumps(data.exchange_rates, ensure_ascii=False)),
    ]
    if rates_updated_at is not None:
        items.append(("rates_updated_at", rates_updated_at))
    if data.color_mode is not None:
        items.append(("color_mode", data.color_mode))
    if data.auto_sync_artist_relations is not None:
        items.append(
            ("auto_sync_artist_relations", "true" if data.auto_sync_artist_relations else "false")
        )

    with conn:
        conn.executemany(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = datetime('now')
            """,
            items,
        )
    return get_app_settings(conn)


def get_spending_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """Calculate total purchase amount for currently held (non-sold) records."""
    settings = get_app_settings(conn)
    display_currency: str = settings["display_currency"]
    rates: dict[str, float] = settings["exchange_rates"]

    held_count = conn.execute(
        "SELECT COUNT(*) FROM records WHERE is_sold = 0"
    ).fetchone()[0]
    sold_count = conn.execute(
        "SELECT COUNT(*) FROM records WHERE is_sold = 1"
    ).fetchone()[0]
    priced_held_count = conn.execute(
        "SELECT COUNT(*) FROM records WHERE is_sold = 0 AND purchase_price IS NOT NULL"
    ).fetchone()[0]

    rows = conn.execute(
        """
        SELECT
            COALESCE(NULLIF(TRIM(UPPER(purchase_currency)), ''), 'TWD') AS currency,
            SUM(purchase_price) AS subtotal
        FROM records
        WHERE is_sold = 0 AND purchase_price IS NOT NULL
        GROUP BY currency
        ORDER BY currency ASC
        """
    ).fetchall()

    breakdown: dict[str, float] = {}
    total_twd = 0.0
    for row in rows:
        currency = row["currency"]
        subtotal = float(row["subtotal"] or 0.0)
        breakdown[currency] = round(subtotal, 2)
        rate_to_twd = rates.get(currency, 1.0)
        total_twd += subtotal * rate_to_twd

    target_rate = rates.get(display_currency, 1.0)
    converted_total = round(total_twd / target_rate, 2) if target_rate > 0 else 0.0

    return {
        "held_count": int(held_count),
        "priced_held_count": int(priced_held_count),
        "unpriced_held_count": max(0, int(held_count) - int(priced_held_count)),
        "sold_count": int(sold_count),
        "display_currency": display_currency,
        "total_amount": converted_total,
        "breakdown_by_currency": breakdown,
    }


# ---------------------------------------------------------------------------
# Artist Aliases & Relations Graph (Scheme B Discogs auto + Scheme A manual)
# ---------------------------------------------------------------------------


def _build_alias_clusters(
    conn: sqlite3.Connection,
) -> tuple[dict[str, set[str]], dict[str, list[str]]]:
    """Build equivalence clusters over normalized artist names & aliases."""
    rows = conn.execute("SELECT artist_name, alias FROM artist_aliases").fetchall()
    parent: dict[str, str] = {}
    display_by_norm: dict[str, list[str]] = {}

    def _register_display(norm: str, raw: str) -> None:
        items = display_by_norm.setdefault(norm, [])
        if raw not in items:
            items.append(raw)

    def _find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: str, b: str) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    for row in rows:
        a_raw = str(row["artist_name"]).strip()
        b_raw = str(row["alias"]).strip()
        a_norm = normalize_search_text(a_raw)
        b_norm = normalize_search_text(b_raw)
        if not a_norm or not b_norm:
            continue
        _register_display(a_norm, a_raw)
        _register_display(b_norm, b_raw)
        _union(a_norm, b_norm)

    by_root: dict[str, set[str]] = {}
    for node in list(parent.keys()):
        root = _find(node)
        by_root.setdefault(root, set()).add(node)

    clusters: dict[str, set[str]] = {}
    for members in by_root.values():
        for node in members:
            clusters[node] = members
    return clusters, display_by_norm


def _expand_artist_search_terms(
    conn: sqlite3.Connection,
    norm_q: str,
    *,
    include_related: bool = False,
) -> set[str]:
    """Expand a normalized query into matching artist alias clusters (and optionally 1-hop relations)."""
    if not norm_q:
        return set()

    clusters, _ = _build_alias_clusters(conn)
    matched_norms: set[str] = set()

    # 1. Alias expansion (always active): exact fuzzy match, or substring when len >= 2
    for member_norm, cluster_members in clusters.items():
        if norm_q == member_norm or (len(norm_q) >= 2 and norm_q in member_norm):
            matched_norms.update(cluster_members)

    if not include_related:
        return matched_norms

    # 2. Seed with records directly matching the query on artist / artist_reading
    seed_norms: set[str] = set(matched_norms)
    pattern = f"%{norm_q}%"
    direct_rows = conn.execute(
        """
        SELECT DISTINCT artist
        FROM records
        WHERE NORM_TEXT(artist) LIKE ? OR NORM_TEXT(artist_reading) LIKE ?
        """,
        (pattern, pattern),
    ).fetchall()
    for row in direct_rows:
        a_norm = normalize_search_text(row["artist"])
        if a_norm:
            seed_norms.add(a_norm)
            if a_norm in clusters:
                seed_norms.update(clusters[a_norm])

    # Also match relation endpoints directly if the user searched a group/member not yet in records
    rel_rows = conn.execute(
        "SELECT source_artist, target_artist FROM artist_relations"
    ).fetchall()
    for row in rel_rows:
        src_norm = normalize_search_text(row["source_artist"])
        dst_norm = normalize_search_text(row["target_artist"])
        for endpoint in (src_norm, dst_norm):
            if not endpoint:
                continue
            if norm_q == endpoint or (len(norm_q) >= 2 and norm_q in endpoint):
                seed_norms.add(endpoint)
                if endpoint in clusters:
                    seed_norms.update(clusters[endpoint])

    if not seed_norms:
        return matched_norms

    # 3. Traverse 1-hop bi-directional artist relations and expand each target's alias cluster
    expanded: set[str] = set(matched_norms)
    for row in rel_rows:
        src_norm = normalize_search_text(row["source_artist"])
        dst_norm = normalize_search_text(row["target_artist"])
        if not src_norm or not dst_norm:
            continue
        src_cluster = clusters.get(src_norm, {src_norm})
        dst_cluster = clusters.get(dst_norm, {dst_norm})
        if seed_norms & src_cluster:
            expanded.update(dst_cluster)
        if seed_norms & dst_cluster:
            expanded.update(src_cluster)

    return expanded


DISCOGS_SYNCED_ARTISTS_SETTING_KEY = "discogs_synced_artists"


def get_discogs_synced_artist_norms(conn: sqlite3.Connection) -> set[str]:
    """Return normalized names of artists already synced from Discogs."""
    synced: set[str] = set()
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?",
        (DISCOGS_SYNCED_ARTISTS_SETTING_KEY,),
    ).fetchone()
    if row and row["value"]:
        try:
            items = json.loads(row["value"])
            if isinstance(items, list):
                for item in items:
                    norm = normalize_search_text(str(item))
                    if norm:
                        synced.add(norm)
        except (TypeError, ValueError):
            pass

    # Also treat anchor artists with existing source='discogs' alias rows as already synced
    # (Do NOT mark target_artist of relations as synced, since their own aliases/groups haven't been fetched yet)
    for r in conn.execute(
        "SELECT DISTINCT artist_name FROM artist_aliases WHERE source = 'discogs'"
    ).fetchall():
        norm = normalize_search_text(r["artist_name"])
        if norm:
            synced.add(norm)
    return synced


def mark_artist_discogs_synced(conn: sqlite3.Connection, artist_name: str) -> None:
    """Record an artist as already synced from Discogs so batch sync can skip it next time."""
    norm = normalize_search_text(artist_name)
    if not norm:
        return
    synced = get_discogs_synced_artist_norms(conn)
    if norm in synced:
        return
    synced.add(norm)
    with conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')
            """,
            (DISCOGS_SYNCED_ARTISTS_SETTING_KEY, json.dumps(sorted(synced), ensure_ascii=False)),
        )


def list_artist_graph(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return all collection artists, unsynced artists, aliases, and bi-directional relations."""
    collection_artists = _distinct_text_values(conn, "artist")
    synced_norms = get_discogs_synced_artist_norms(conn)
    unsynced_artists = [
        name for name in collection_artists if normalize_search_text(name) not in synced_norms
    ]
    alias_rows = conn.execute(
        """
        SELECT id, artist_name, alias, source, created_at
        FROM artist_aliases
        ORDER BY CASE WHEN source = 'manual' THEN 0 ELSE 1 END,
                 artist_name COLLATE NOCASE ASC,
                 alias COLLATE NOCASE ASC
        """
    ).fetchall()
    relation_rows = conn.execute(
        """
        SELECT id, source_artist, target_artist, relation_type, source, created_at
        FROM artist_relations
        ORDER BY CASE WHEN source = 'manual' THEN 0 ELSE 1 END,
                 source_artist COLLATE NOCASE ASC,
                 target_artist COLLATE NOCASE ASC
        """
    ).fetchall()
    return {
        "collection_artists": collection_artists,
        "unsynced_artists": unsynced_artists,
        "aliases": [dict(r) for r in alias_rows],
        "relations": [dict(r) for r in relation_rows],
    }


def create_artist_alias(
    conn: sqlite3.Connection,
    data: ArtistAliasCreate,
    *,
    source: str = "manual",
) -> dict[str, Any]:
    """Create (or return existing) artist alias while preserving manual priority."""
    artist_norm = normalize_search_text(data.artist_name)
    alias_norm = normalize_search_text(data.alias)
    if not artist_norm or not alias_norm or artist_norm == alias_norm:
        raise ValueError("藝人名稱與別名不可相同或為空。")

    existing = conn.execute(
        """
        SELECT id, artist_name, alias, source, created_at
        FROM artist_aliases
        WHERE (NORM_TEXT(artist_name) = ? AND NORM_TEXT(alias) = ?)
           OR (NORM_TEXT(artist_name) = ? AND NORM_TEXT(alias) = ?)
        LIMIT 1
        """,
        (artist_norm, alias_norm, alias_norm, artist_norm),
    ).fetchone()
    if existing is not None:
        if source == "manual" and existing["source"] != "manual":
            with conn:
                conn.execute(
                    "UPDATE artist_aliases SET source = 'manual' WHERE id = ?",
                    (existing["id"],),
                )
            updated = conn.execute(
                "SELECT id, artist_name, alias, source, created_at FROM artist_aliases WHERE id = ?",
                (existing["id"],),
            ).fetchone()
            return dict(updated)
        return dict(existing)

    with conn:
        cursor = conn.execute(
            """
            INSERT INTO artist_aliases (artist_name, alias, source)
            VALUES (?, ?, ?)
            """,
            (data.artist_name, data.alias, source),
        )
        new_id = int(cursor.lastrowid)

    row = conn.execute(
        "SELECT id, artist_name, alias, source, created_at FROM artist_aliases WHERE id = ?",
        (new_id,),
    ).fetchone()
    return dict(row)


def delete_artist_alias(conn: sqlite3.Connection, alias_id: int) -> bool:
    with conn:
        cursor = conn.execute("DELETE FROM artist_aliases WHERE id = ?", (alias_id,))
    return cursor.rowcount > 0


def create_artist_relation(
    conn: sqlite3.Connection,
    data: ArtistRelationCreate,
    *,
    source: str = "manual",
) -> dict[str, Any]:
    """Create (or return existing) artist relation while preserving manual priority."""
    src_norm = normalize_search_text(data.source_artist)
    dst_norm = normalize_search_text(data.target_artist)
    if not src_norm or not dst_norm or src_norm == dst_norm:
        raise ValueError("關聯的兩位藝人名稱不可相同或為空。")

    existing = conn.execute(
        """
        SELECT id, source_artist, target_artist, relation_type, source, created_at
        FROM artist_relations
        WHERE (NORM_TEXT(source_artist) = ? AND NORM_TEXT(target_artist) = ?)
           OR (NORM_TEXT(source_artist) = ? AND NORM_TEXT(target_artist) = ?)
        LIMIT 1
        """,
        (src_norm, dst_norm, dst_norm, src_norm),
    ).fetchone()
    if existing is not None:
        if source == "manual" and existing["source"] != "manual":
            with conn:
                conn.execute(
                    "UPDATE artist_relations SET relation_type = ?, source = 'manual' WHERE id = ?",
                    (data.relation_type, existing["id"]),
                )
            updated = conn.execute(
                """
                SELECT id, source_artist, target_artist, relation_type, source, created_at
                FROM artist_relations WHERE id = ?
                """,
                (existing["id"],),
            ).fetchone()
            return dict(updated)
        return dict(existing)

    with conn:
        cursor = conn.execute(
            """
            INSERT INTO artist_relations (source_artist, target_artist, relation_type, source)
            VALUES (?, ?, ?, ?)
            """,
            (data.source_artist, data.target_artist, data.relation_type, source),
        )
        new_id = int(cursor.lastrowid)

    row = conn.execute(
        """
        SELECT id, source_artist, target_artist, relation_type, source, created_at
        FROM artist_relations WHERE id = ?
        """,
        (new_id,),
    ).fetchone()
    return dict(row)


def delete_artist_relation(conn: sqlite3.Connection, relation_id: int) -> bool:
    with conn:
        cursor = conn.execute("DELETE FROM artist_relations WHERE id = ?", (relation_id,))
    return cursor.rowcount > 0


def save_discogs_artist_graph(
    conn: sqlite3.Connection,
    graph_data: dict[str, Any],
) -> tuple[int, int]:
    """Persist Discogs-fetched aliases & relations without overwriting manual records."""
    anchor = str(graph_data.get("artist_name") or "").strip()
    if not anchor:
        return 0, 0

    aliases_added = 0
    relations_added = 0

    existing_alias_pairs = {
        tuple(sorted((normalize_search_text(r["artist_name"]), normalize_search_text(r["alias"]))))
        for r in conn.execute("SELECT artist_name, alias FROM artist_aliases").fetchall()
    }
    existing_rel_pairs = {
        tuple(sorted((normalize_search_text(r["source_artist"]), normalize_search_text(r["target_artist"]))))
        for r in conn.execute("SELECT source_artist, target_artist FROM artist_relations").fetchall()
    }

    with conn:
        for alias in graph_data.get("aliases") or []:
            clean_alias = str(alias).strip()
            a_norm = normalize_search_text(anchor)
            b_norm = normalize_search_text(clean_alias)
            if not clean_alias or not a_norm or not b_norm or a_norm == b_norm:
                continue
            pair = tuple(sorted((a_norm, b_norm)))
            if pair in existing_alias_pairs:
                continue
            conn.execute(
                """
                INSERT OR IGNORE INTO artist_aliases (artist_name, alias, source)
                VALUES (?, ?, 'discogs')
                """,
                (anchor, clean_alias),
            )
            existing_alias_pairs.add(pair)
            aliases_added += 1

        for rel in graph_data.get("relations") or []:
            src = str(rel.get("source_artist") or "").strip()
            dst = str(rel.get("target_artist") or "").strip()
            rel_type = str(rel.get("relation_type") or "member").strip().lower()
            if rel_type not in ("member", "related"):
                rel_type = "related"
            s_norm = normalize_search_text(src)
            d_norm = normalize_search_text(dst)
            if not src or not dst or not s_norm or not d_norm or s_norm == d_norm:
                continue
            pair = tuple(sorted((s_norm, d_norm)))
            if pair in existing_rel_pairs:
                continue
            conn.execute(
                """
                INSERT OR IGNORE INTO artist_relations (source_artist, target_artist, relation_type, source)
                VALUES (?, ?, ?, 'discogs')
                """,
                (src, dst, rel_type),
            )
            existing_rel_pairs.add(pair)
            relations_added += 1

    mark_artist_discogs_synced(conn, anchor)
    return aliases_added, relations_added


def get_related_records_for_record(
    conn: sqlite3.Connection,
    record_id: int,
) -> Optional[dict[str, Any]]:
    """Find aliases, related artists, and other collection records related to record_id."""
    target = conn.execute(
        "SELECT id, artist FROM records WHERE id = ?",
        (record_id,),
    ).fetchone()
    if target is None:
        return None

    artist = str(target["artist"])
    base_norm = normalize_search_text(artist)
    clusters, display_by_norm = _build_alias_clusters(conn)
    same_cluster = set(clusters.get(base_norm, {base_norm})) if base_norm else set()

    # Human-readable aliases of this artist
    aliases: list[str] = []
    seen_alias_lower: set[str] = {artist.lower()}
    for m_norm in same_cluster:
        if m_norm == base_norm:
            continue
        for disp in display_by_norm.get(m_norm, []):
            if disp.lower() not in seen_alias_lower:
                seen_alias_lower.add(disp.lower())
                aliases.append(disp)

    # 1-hop related artists via artist_relations
    related_norm_to_type: dict[str, str] = {}
    related_artists_display: list[str] = []
    seen_rel_display: set[str] = set()

    rel_rows = conn.execute(
        "SELECT source_artist, target_artist, relation_type FROM artist_relations"
    ).fetchall()
    for row in rel_rows:
        src = str(row["source_artist"]).strip()
        dst = str(row["target_artist"]).strip()
        rel_type = str(row["relation_type"] or "related")
        s_norm = normalize_search_text(src)
        d_norm = normalize_search_text(dst)
        if not s_norm or not d_norm:
            continue
        s_cluster = clusters.get(s_norm, {s_norm})
        d_cluster = clusters.get(d_norm, {d_norm})

        if same_cluster & s_cluster and not (same_cluster & d_cluster):
            if dst.lower() not in seen_rel_display:
                seen_rel_display.add(dst.lower())
                related_artists_display.append(dst)
            for node in d_cluster:
                related_norm_to_type.setdefault(node, rel_type)
        elif same_cluster & d_cluster and not (same_cluster & s_cluster):
            if src.lower() not in seen_rel_display:
                seen_rel_display.add(src.lower())
                related_artists_display.append(src)
            for node in s_cluster:
                related_norm_to_type.setdefault(node, rel_type)

    candidate_norms = sorted(same_cluster | set(related_norm_to_type.keys()))
    related_records: list[dict[str, Any]] = []
    if candidate_norms:
        placeholders = ", ".join("?" for _ in candidate_norms)
        rows = conn.execute(
            f"""
            SELECT
                r.*,
                (SELECT COUNT(*) FROM tracks t WHERE t.record_id = r.id) AS track_count
            FROM records r
            WHERE r.id != ? AND NORM_TEXT(r.artist) IN ({placeholders})
            ORDER BY r.year IS NULL ASC, r.year ASC, r.title COLLATE NOCASE ASC
            """,
            [record_id, *candidate_norms],
        ).fetchall()

        for row in rows:
            item = _serialize_record_row(row)
            r_norm = normalize_search_text(item["artist"])
            if r_norm in same_cluster:
                item["match_kind"] = "same_artist"
                item["relation_type"] = None
            else:
                item["match_kind"] = "related_artist"
                item["relation_type"] = related_norm_to_type.get(r_norm, "related")
            related_records.append(item)

        # Put cross-artist related records first (e.g. YMO <-> Ryuichi Sakamoto), then same-artist albums
        related_records.sort(
            key=lambda r: (
                0 if r["match_kind"] == "related_artist" else 1,
                r["artist"].lower(),
                r["year"] if r["year"] is not None else 9999,
                r["title"].lower(),
            )
        )

    return {
        "artist": artist,
        "aliases": sorted(aliases, key=str.lower),
        "related_artists": sorted(related_artists_display, key=str.lower),
        "related_records": related_records,
    }
