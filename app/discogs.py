"""Discogs API search and release detail parser."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, Optional

from dotenv import load_dotenv
import httpx

from app.database import DATA_DIR, ENV_PATH, normalize_search_text

DISCOGS_API_BASE = "https://api.discogs.com"
DEFAULT_USER_AGENT = "VinylArchiveLocalApp/1.0"
REQUEST_TIMEOUT_SECONDS = 15.0
DISCOGS_TOKEN_FILE = DATA_DIR / "discogs_token.json"
PLACEHOLDER_TOKENS = {
    "",
    "your_personal_access_token_here",
    "your_token_here",
}

_DISAMBIGUATION_RE = re.compile(r"\s+\(\d+\)$")
_BARCODE_STRIP_RE = re.compile(r"[\s\-]+")
_SIDE_LETTER_RE = re.compile(r"^([A-Za-z])")
_DASH_DISC_RE = re.compile(r"^(?:LP|CD|DISC)?\s*(\d+)\s*[-.]", re.IGNORECASE)
_EDITION_EXCLUDE = {"vinyl", "album", "lp", "12\"", "10\"", "7\"", "stereo", "mono", "33 ⅓ rpm", "45 rpm"}
_ENV_LOADED = False
_LAST_RATELIMIT_REMAINING: Optional[int] = None


def get_last_ratelimit_remaining() -> Optional[int]:
    """Return the latest X-Discogs-Ratelimit-Remaining value observed, if any."""
    return _LAST_RATELIMIT_REMAINING


def _ensure_env_loaded() -> None:
    global _ENV_LOADED
    if not _ENV_LOADED:
        load_dotenv(dotenv_path=ENV_PATH, override=False)
        load_dotenv(override=False)
        _ENV_LOADED = True


class DiscogsAPIError(Exception):
    """Structured error raised when Discogs API configuration or requests fail."""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        retry_after: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.retry_after = retry_after


def _read_saved_token(token_path: Optional[Path] = None) -> str:
    path = token_path or DISCOGS_TOKEN_FILE
    if not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return str(data.get("token") or "").strip()
    except (OSError, ValueError):
        return ""
    return ""


def _mask_token(token: str) -> Optional[str]:
    clean = token.strip()
    if not clean:
        return None
    if len(clean) <= 8:
        return f"{clean[:2]}***"
    return f"{clean[:4]}...{clean[-4:]}"


def get_discogs_token_status(token_path: Optional[Path] = None) -> dict[str, Any]:
    """Return safe public status of Discogs token configuration (never exposes full token)."""
    _ensure_env_loaded()
    saved = _read_saved_token(token_path)
    if saved and saved.lower() not in PLACEHOLDER_TOKENS:
        return {
            "configured": True,
            "source": "settings",
            "token_preview": _mask_token(saved),
        }

    env_token = (os.getenv("DISCOGS_TOKEN") or "").strip()
    if env_token and env_token.lower() not in PLACEHOLDER_TOKENS:
        return {
            "configured": True,
            "source": "env",
            "token_preview": _mask_token(env_token),
        }

    return {
        "configured": False,
        "source": "none",
        "token_preview": None,
    }


def save_discogs_token(token: str, token_path: Optional[Path] = None) -> dict[str, Any]:
    """Persist user's personal Discogs token into local 0600 file (excluded from .zip backups)."""
    cleaned = token.strip()
    if not cleaned or cleaned.lower() in PLACEHOLDER_TOKENS:
        raise DiscogsAPIError(400, "請輸入有效的 Discogs Personal Access Token。")

    path = token_path or DISCOGS_TOKEN_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"token": cleaned}, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return get_discogs_token_status(token_path)


def clear_discogs_token(token_path: Optional[Path] = None) -> dict[str, Any]:
    """Delete locally saved Discogs token file."""
    path = token_path or DISCOGS_TOKEN_FILE
    if path.is_file():
        path.unlink()
    return get_discogs_token_status(token_path)


def get_discogs_config(token_path: Optional[Path] = None) -> tuple[str, str]:
    """Read DISCOGS_TOKEN (from local settings file first, then .env) and User-Agent."""
    _ensure_env_loaded()
    token = _read_saved_token(token_path)
    if not token or token.lower() in PLACEHOLDER_TOKENS:
        token = (os.getenv("DISCOGS_TOKEN") or "").strip()
    user_agent = (os.getenv("DISCOGS_USER_AGENT") or DEFAULT_USER_AGENT).strip() or DEFAULT_USER_AGENT
    if token.lower() in PLACEHOLDER_TOKENS:
        raise DiscogsAPIError(
            503,
            "尚未設定 Discogs Token，請至「設定 → Discogs 設定」填入你的 Personal Access Token。",
        )
    return token, user_agent


def get_discogs_user_agent() -> str:
    """Return configured Discogs User-Agent without requiring a token."""
    _ensure_env_loaded()
    return (os.getenv("DISCOGS_USER_AGENT") or DEFAULT_USER_AGENT).strip() or DEFAULT_USER_AGENT


def _clean_discogs_name(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    cleaned = _DISAMBIGUATION_RE.sub("", str(name).strip()).strip()
    return cleaned or None


def _extract_barcode_digits(query: str) -> Optional[str]:
    compact = _BARCODE_STRIP_RE.sub("", query.strip())
    if compact.isdigit() and len(compact) in (12, 13):
        return compact
    return None


def _infer_disc_no(position: str) -> int:
    pos = position.strip()
    if not pos:
        return 1
    dash_match = _DASH_DISC_RE.match(pos)
    if dash_match:
        return max(1, int(dash_match.group(1)))
    letter_match = _SIDE_LETTER_RE.match(pos)
    if letter_match:
        side_idx = ord(letter_match.group(1).upper()) - ord("A")
        if 0 <= side_idx < 26:
            return (side_idx // 2) + 1
    return 1


def _request_discogs_json(path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    token, user_agent = get_discogs_config()
    headers = {
        "Authorization": f"Discogs token={token}",
        "User-Agent": user_agent,
        "Accept": "application/json",
    }
    url = f"{DISCOGS_API_BASE}{path}"
    global _LAST_RATELIMIT_REMAINING
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=True) as client:
            response = client.get(url, params=params, headers=headers)
    except httpx.TimeoutException as exc:
        raise DiscogsAPIError(504, "連線 Discogs API 逾時，請稍後再試。") from exc
    except httpx.HTTPError as exc:
        raise DiscogsAPIError(502, f"無法連線至 Discogs API：{exc}") from exc

    rem_raw = response.headers.get("X-Discogs-Ratelimit-Remaining")
    if rem_raw is not None:
        try:
            _LAST_RATELIMIT_REMAINING = int(str(rem_raw).strip())
        except ValueError:
            pass

    if response.status_code == 401:
        raise DiscogsAPIError(
            401,
            "Discogs API 驗證失敗（401），請至「設定 → Discogs 設定」確認個人 Token 是否正確或已失效。",
        )
    if response.status_code == 404:
        raise DiscogsAPIError(404, "在 Discogs 找不到指定的資料。")
    if response.status_code == 429:
        retry_after = 60
        ra_raw = response.headers.get("Retry-After")
        if ra_raw is not None:
            try:
                retry_after = max(15, min(120, int(float(str(ra_raw).strip()))))
            except ValueError:
                retry_after = 60
        raise DiscogsAPIError(
            429,
            f"Discogs API 請求次數已達上限（429 Rate Limit），請稍候約 {retry_after} 秒後再試。",
            retry_after=retry_after,
        )
    if response.status_code >= 400:
        raise DiscogsAPIError(
            502,
            f"Discogs API 回傳錯誤（HTTP {response.status_code}），請稍後再試。",
        )

    try:
        data = response.json()
    except ValueError as exc:
        raise DiscogsAPIError(502, "Discogs API 回傳資料格式異常。") from exc
    return data


def search_releases(q: str, *, per_page: int = 12) -> list[dict[str, Any]]:
    """Search Discogs vinyl releases using barcode detection or keyword search."""
    keyword = q.strip()
    if not keyword:
        raise DiscogsAPIError(400, "請輸入搜尋關鍵字、目錄編號或條碼。")

    barcode_digits = _extract_barcode_digits(keyword)
    if barcode_digits:
        params: dict[str, Any] = {
            "barcode": barcode_digits,
            "type": "release",
            "format": "Vinyl",
            "per_page": per_page,
        }
        payload = _request_discogs_json("/database/search", params=params)
        raw_results = payload.get("results") or []
        if not raw_results:
            # Fallback without format restriction in case Discogs omitted Vinyl format tag
            fallback_params = {
                "barcode": barcode_digits,
                "type": "release",
                "per_page": per_page,
            }
            raw_results = _request_discogs_json("/database/search", params=fallback_params).get("results") or []
    else:
        params = {
            "q": keyword,
            "type": "release",
            "format": "Vinyl",
            "per_page": per_page,
        }
        raw_results = _request_discogs_json("/database/search", params=params).get("results") or []

    results: list[dict[str, Any]] = []
    for item in raw_results:
        release_id = item.get("id")
        if release_id is None:
            continue
        labels = item.get("label") or []
        formats = item.get("format") or []
        barcodes = item.get("barcode") or []
        raw_year = item.get("year")
        parsed_year: Optional[int] = None
        if raw_year is not None:
            try:
                y = int(str(raw_year).strip())
                if 1800 <= y <= 2100:
                    parsed_year = y
            except ValueError:
                pass

        results.append(
            {
                "id": int(release_id),
                "title": str(item.get("title") or "").strip(),
                "year": parsed_year,
                "country": (item.get("country") or None),
                "label": _clean_discogs_name(labels[0]) if labels else None,
                "catno": (item.get("catno") or None) if str(item.get("catno") or "").lower() != "none" else None,
                "format": ", ".join(str(f) for f in formats[:3]) if formats else None,
                "barcode": str(barcodes[0]).strip() if barcodes else None,
                "thumb": item.get("thumb") or None,
                "cover_image": item.get("cover_image") or None,
            }
        )
    return results


def _parse_format_and_edition(formats: list[dict[str, Any]]) -> tuple[int, Optional[str], Optional[str]]:
    if not formats:
        return 1, None, None

    first = formats[0]
    try:
        disc_count = max(1, int(str(first.get("qty") or "1").strip()))
    except ValueError:
        disc_count = 1

    descriptions = [str(d).strip() for d in (first.get("descriptions") or []) if str(d).strip()]
    desc_lower = {d.lower() for d in descriptions}

    fmt_label: Optional[str] = None
    if "lp" in desc_lower:
        fmt_label = f"{disc_count}LP" if disc_count > 1 else "LP"
    elif '12"' in desc_lower:
        fmt_label = f'{disc_count}x12"' if disc_count > 1 else '12"'
    elif '7"' in desc_lower:
        fmt_label = f'{disc_count}x7"' if disc_count > 1 else '7"'
    elif '10"' in desc_lower:
        fmt_label = f'{disc_count}x10"' if disc_count > 1 else '10"'
    elif first.get("name"):
        base_name = str(first["name"]).strip()
        fmt_label = f"{disc_count}x{base_name}" if disc_count > 1 else base_name

    edition_parts = [d for d in descriptions if d.lower() not in _EDITION_EXCLUDE]
    free_text = str(first.get("text") or "").strip()
    if free_text:
        edition_parts.append(free_text)
    edition = ", ".join(edition_parts) if edition_parts else None
    return disc_count, fmt_label, edition


def _extract_primary_cover_url(images: list[dict[str, Any]]) -> Optional[str]:
    if not images:
        return None
    for img in images:
        if img.get("type") == "primary" and img.get("uri"):
            return str(img["uri"]).strip()
    for img in images:
        if img.get("uri"):
            return str(img["uri"]).strip()
    return None


def _extract_tracks(tracklist: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tracks: list[dict[str, Any]] = []
    auto_idx = 1

    def _collect(items: list[dict[str, Any]]) -> None:
        nonlocal auto_idx
        for entry in items:
            entry_type = str(entry.get("type_") or "track").strip().lower()
            if entry_type == "heading":
                continue
            if entry_type == "index" and isinstance(entry.get("sub_tracks"), list):
                _collect(entry["sub_tracks"])
                continue
            if entry_type != "track":
                continue

            title = str(entry.get("title") or "").strip()
            if not title:
                continue
            position = str(entry.get("position") or "").strip() or str(auto_idx)
            duration = str(entry.get("duration") or "").strip() or None
            tracks.append(
                {
                    "disc_no": _infer_disc_no(position),
                    "position": position,
                    "title": title,
                    "duration": duration,
                }
            )
            auto_idx += 1

    _collect(tracklist)
    return tracks


def parse_release_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert raw Discogs Release JSON into Vinyl Archive record + tracks schema."""
    artists = raw.get("artists") or []
    artist = _clean_discogs_name(artists[0].get("name")) if artists else None
    raw_artist_id = artists[0].get("id") if artists else None
    discogs_artist_id: Optional[int] = None
    if raw_artist_id is not None:
        try:
            discogs_artist_id = int(raw_artist_id)
        except (ValueError, TypeError):
            discogs_artist_id = None
    title = str(raw.get("title") or "").strip()

    raw_year = raw.get("year")
    year: Optional[int] = None
    if raw_year is not None:
        try:
            y = int(raw_year)
            if 1800 <= y <= 2100:
                year = y
        except (ValueError, TypeError):
            pass

    labels = raw.get("labels") or []
    label: Optional[str] = None
    catalog_no: Optional[str] = None
    if labels:
        label = _clean_discogs_name(labels[0].get("name"))
        raw_cat = str(labels[0].get("catno") or "").strip()
        if raw_cat and raw_cat.lower() != "none":
            catalog_no = raw_cat

    barcode: Optional[str] = None
    for ident in raw.get("identifiers") or []:
        if str(ident.get("type") or "").strip().lower() == "barcode":
            val = str(ident.get("value") or "").strip()
            if val:
                barcode = val
                break

    disc_count, fmt, edition = _parse_format_and_edition(raw.get("formats") or [])
    cover_url = _extract_primary_cover_url(raw.get("images") or [])
    tracks = _extract_tracks(raw.get("tracklist") or [])

    return {
        "artist": artist or "",
        "title": title,
        "year": year,
        "disc_count": disc_count,
        "format": fmt,
        "label": label,
        "catalog_no": catalog_no,
        "barcode": barcode,
        "country": (str(raw.get("country") or "").strip() or None),
        "edition": edition,
        "discogs_release_id": int(raw["id"]) if raw.get("id") is not None else None,
        "discogs_artist_id": discogs_artist_id,
        "cover_url": cover_url,
        "tracks": tracks,
    }


def get_release_detail(release_id: int) -> dict[str, Any]:
    """Fetch and parse a single Discogs release by ID."""
    raw = _request_discogs_json(f"/releases/{release_id}")
    return parse_release_payload(raw)


def _search_discogs_artist_id(artist_name: str) -> Optional[int]:
    """Find the closest matching Discogs artist ID for an artist name."""
    keyword = artist_name.strip()
    if not keyword:
        return None
    payload = _request_discogs_json(
        "/database/search",
        params={"q": keyword, "type": "artist", "per_page": 6},
    )
    results = payload.get("results") or []
    if not results:
        return None

    target_norm = normalize_search_text(keyword)
    for item in results:
        title = _clean_discogs_name(item.get("title"))
        if title and normalize_search_text(title) == target_norm and item.get("id") is not None:
            return int(item["id"])
    first_id = results[0].get("id")
    return int(first_id) if first_id is not None else None


def parse_artist_payload(
    raw: dict[str, Any],
    *,
    requested_name: Optional[str] = None,
) -> dict[str, Any]:
    """Parse Discogs /artists/{id} payload into normalized aliases and relations."""
    canonical = _clean_discogs_name(raw.get("name")) or (requested_name or "").strip()
    anchor = (requested_name or "").strip() or canonical
    anchor_norm = normalize_search_text(anchor)

    seen_alias_norms: set[str] = {anchor_norm} if anchor_norm else set()
    aliases: list[str] = []

    def _add_alias(candidate: Optional[str]) -> None:
        cleaned = _clean_discogs_name(candidate)
        if not cleaned:
            return
        norm = normalize_search_text(cleaned)
        if not norm or norm in seen_alias_norms:
            return
        seen_alias_norms.add(norm)
        aliases.append(cleaned)

    if canonical and normalize_search_text(canonical) != anchor_norm:
        _add_alias(canonical)

    for nv in raw.get("namevariations") or []:
        if isinstance(nv, str):
            _add_alias(nv)

    for al in raw.get("aliases") or []:
        if isinstance(al, dict):
            _add_alias(al.get("name"))

    seen_rel_keys: set[tuple[str, str, str]] = set()
    relations: list[dict[str, str]] = []

    # Band -> members
    for member in raw.get("members") or []:
        if not isinstance(member, dict):
            continue
        member_name = _clean_discogs_name(member.get("name"))
        if not member_name or normalize_search_text(member_name) == anchor_norm:
            continue
        key = (normalize_search_text(anchor), normalize_search_text(member_name), "member")
        if key not in seen_rel_keys:
            seen_rel_keys.add(key)
            relations.append(
                {
                    "source_artist": anchor,
                    "target_artist": member_name,
                    "relation_type": "member",
                }
            )

    # Solo artist -> groups
    for group in raw.get("groups") or []:
        if not isinstance(group, dict):
            continue
        group_name = _clean_discogs_name(group.get("name"))
        if not group_name or normalize_search_text(group_name) == anchor_norm:
            continue
        key = (normalize_search_text(group_name), normalize_search_text(anchor), "member")
        if key not in seen_rel_keys:
            seen_rel_keys.add(key)
            relations.append(
                {
                    "source_artist": group_name,
                    "target_artist": anchor,
                    "relation_type": "member",
                }
            )

    return {
        "discogs_artist_id": int(raw["id"]) if raw.get("id") is not None else None,
        "artist_name": anchor,
        "canonical_name": canonical,
        "aliases": aliases[:40],
        "relations": relations[:40],
    }


def fetch_artist_graph(
    artist_name: str,
    *,
    discogs_artist_id: Optional[int] = None,
) -> dict[str, Any]:
    """Fetch an artist's Discogs aliases (namevariations/aliases) and members/groups."""
    clean_name = artist_name.strip()
    if not clean_name and discogs_artist_id is None:
        raise DiscogsAPIError(400, "請輸入要同步的藝人名稱。")

    artist_id = discogs_artist_id
    if artist_id is None:
        artist_id = _search_discogs_artist_id(clean_name)
    if artist_id is None:
        raise DiscogsAPIError(404, f"在 Discogs 找不到藝人「{clean_name}」的關聯資料，可改用手動新增。")

    raw = _request_discogs_json(f"/artists/{artist_id}")
    return parse_artist_payload(raw, requested_name=clean_name or None)
