"""Google Drive OAuth 2.0 and REST API v3 backup integration (httpx-based)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import time
from typing import Any, Optional
from urllib.parse import urlencode

from dotenv import load_dotenv
import httpx

from app.database import DATA_DIR, ENV_PATH

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_BASE = "https://www.googleapis.com/upload/drive/v3"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
BACKUP_FOLDER_NAME = "Crate Backups"
REQUEST_TIMEOUT_SECONDS = 30.0
TOKEN_FILE_PATH = DATA_DIR / "gdrive_token.json"

# Optional built-in Desktop App OAuth credentials loaded from gitignored `app/_oauth_builtin.py`.
# Uses PKCE (S256) with dynamic loopback redirect URIs (http://127.0.0.1:<port>/api/gdrive/callback).
try:
    from app._oauth_builtin import (  # type: ignore[import-not-found]
        BUILTIN_GOOGLE_CLIENT_ID,
        BUILTIN_GOOGLE_CLIENT_SECRET,
    )
except ImportError:
    BUILTIN_GOOGLE_CLIENT_ID = ""
    BUILTIN_GOOGLE_CLIENT_SECRET = ""

# In-memory CSRF + PKCE store: {state_token: (created_at, redirect_uri, code_verifier)}
_PENDING_OAUTH_STATES: dict[str, tuple[float, str, str]] = {}
_STATE_TTL_SECONDS = 600.0
_ENV_LOADED = False


def _ensure_env_loaded() -> None:
    global _ENV_LOADED
    if not _ENV_LOADED:
        load_dotenv(dotenv_path=ENV_PATH, override=False)
        load_dotenv(override=False)
        _ENV_LOADED = True


def _generate_pkce_pair() -> tuple[str, str]:
    """Generate RFC 7636 PKCE (code_verifier, S256 code_challenge)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class GoogleDriveError(Exception):
    """Structured error for Google Drive OAuth or API operations."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _read_token_store(token_path: Optional[Path] = None) -> dict[str, Any]:
    path = token_path or TOKEN_FILE_PATH
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_token_store(data: dict[str, Any], token_path: Optional[Path] = None) -> None:
    path = token_path or TOKEN_FILE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def get_oauth_credentials(token_path: Optional[Path] = None) -> tuple[str, str, str]:
    """Return (client_id, client_secret, source) from local store, .env, or built-in Desktop config."""
    _ensure_env_loaded()
    store = _read_token_store(token_path)

    stored_id = str(store.get("client_id") or "").strip()
    stored_secret = str(store.get("client_secret") or "").strip()
    if stored_id:
        return stored_id, stored_secret, "settings"

    env_id = (os.getenv("GOOGLE_CLIENT_ID") or "").strip()
    env_secret = (os.getenv("GOOGLE_CLIENT_SECRET") or "").strip()
    if env_id:
        return env_id, env_secret, "env"

    builtin_id = BUILTIN_GOOGLE_CLIENT_ID.strip()
    builtin_secret = BUILTIN_GOOGLE_CLIENT_SECRET.strip()
    if builtin_id:
        return builtin_id, builtin_secret, "builtin"

    return "", "", "none"


def save_oauth_credentials(
    client_id: str,
    client_secret: Optional[str] = None,
    token_path: Optional[Path] = None,
) -> None:
    cid = client_id.strip()
    csec = (client_secret or "").strip()
    if not cid:
        raise GoogleDriveError(400, "請填寫 Google OAuth Client ID。")
    store = _read_token_store(token_path)
    prev_id = str(store.get("client_id") or "").strip()
    store["client_id"] = cid
    if csec:
        store["client_secret"] = csec
    elif prev_id != cid:
        # Only clear secret when switching to a different Client ID without supplying a new secret
        store.pop("client_secret", None)
    _write_token_store(store, token_path)


def get_connection_status(
    *,
    redirect_uri: str = "http://127.0.0.1:8000/api/gdrive/callback",
    token_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Return safe public status of Google Drive binding (never exposes secrets/tokens)."""
    client_id, _client_secret, cred_source = get_oauth_credentials(token_path)
    store = _read_token_store(token_path)
    connected = bool(store.get("refresh_token") or store.get("access_token"))
    return {
        "connected": connected,
        "has_credentials": bool(client_id),
        "credentials_source": cred_source,
        "client_id_preview": (f"{client_id[:12]}...{client_id[-12:]}" if len(client_id) > 28 else client_id)
        if client_id
        else None,
        "account_email": store.get("account_email") if connected else None,
        "account_name": store.get("account_name") if connected else None,
        "folder_name": BACKUP_FOLDER_NAME,
        "redirect_uri": redirect_uri,
    }


def _cleanup_expired_states() -> None:
    now = time.time()
    expired = [k for k, (ts, _, _) in _PENDING_OAUTH_STATES.items() if now - ts > _STATE_TTL_SECONDS]
    for k in expired:
        _PENDING_OAUTH_STATES.pop(k, None)


def build_auth_url(
    *,
    redirect_uri: str,
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    token_path: Optional[Path] = None,
) -> str:
    """Optionally store custom OAuth credentials and generate a PKCE-protected Google OAuth 2.0 URL."""
    if client_id and client_id.strip():
        save_oauth_credentials(client_id, client_secret, token_path=token_path)

    cid, _csec, _ = get_oauth_credentials(token_path)
    if not cid:
        raise GoogleDriveError(
            400,
            "尚未設定 Google OAuth Client ID，請先展開「進階設定」輸入後再點擊登入。",
        )

    _cleanup_expired_states()
    state_token = secrets.token_urlsafe(24)
    code_verifier, code_challenge = _generate_pkce_pair()
    _PENDING_OAUTH_STATES[state_token] = (time.time(), redirect_uri, code_verifier)

    params = {
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": DRIVE_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state_token,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def complete_oauth_callback(
    code: str,
    state_token: str,
    *,
    token_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Validate OAuth state + PKCE verifier, exchange authorization code for tokens, and save locally."""
    _cleanup_expired_states()
    entry = _PENDING_OAUTH_STATES.pop(state_token, None)
    if entry is None:
        raise GoogleDriveError(400, "授權狀態已逾時或無效，請回到設定重新點擊「使用 Google 帳號登入」。")
    _, redirect_uri, code_verifier = entry

    cid, csec, _ = get_oauth_credentials(token_path)
    if not cid:
        raise GoogleDriveError(400, "找不到 Google OAuth 設定，請重新設定後再試。")

    token_form: dict[str, str] = {
        "code": code,
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": code_verifier,
    }
    if csec:
        token_form["client_secret"] = csec

    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            token_res = client.post(
                GOOGLE_TOKEN_URL,
                data=token_form,
            )
            if token_res.status_code >= 400:
                detail = token_res.text
                try:
                    err_json = token_res.json()
                    detail = err_json.get("error_description") or err_json.get("error") or detail
                except ValueError:
                    pass
                raise GoogleDriveError(400, f"Google 授權交換失敗：{detail}")
            token_data = token_res.json()

            access_token = token_data.get("access_token")
            if not access_token:
                raise GoogleDriveError(400, "Google 未回傳有效的 Access Token。")

            # Fetch connected Google Drive user info
            account_email: Optional[str] = None
            account_name: Optional[str] = None
            about_res = client.get(
                f"{DRIVE_API_BASE}/about",
                params={"fields": "user(emailAddress,displayName)"},
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if about_res.status_code == 200:
                user_info = (about_res.json() or {}).get("user") or {}
                account_email = user_info.get("emailAddress")
                account_name = user_info.get("displayName")
    except GoogleDriveError:
        raise
    except httpx.HTTPError as exc:
        raise GoogleDriveError(502, f"連線 Google 授權伺服器失敗：{exc}") from exc

    store = _read_token_store(token_path)
    store["access_token"] = access_token
    if token_data.get("refresh_token"):
        store["refresh_token"] = token_data["refresh_token"]
    expires_in = int(token_data.get("expires_in") or 3600)
    store["expires_at"] = time.time() + max(60, expires_in - 60)
    store["account_email"] = account_email
    store["account_name"] = account_name
    store.pop("folder_id", None)
    _write_token_store(store, token_path)
    return get_connection_status(redirect_uri=redirect_uri, token_path=token_path)


def disconnect_google_drive(
    *,
    clear_credentials: bool = False,
    token_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Revoke token (best-effort) and disconnect Google Drive from local app."""
    store = _read_token_store(token_path)
    token_to_revoke = store.get("refresh_token") or store.get("access_token")
    if token_to_revoke:
        try:
            with httpx.Client(timeout=5.0) as client:
                client.post(GOOGLE_REVOKE_URL, params={"token": token_to_revoke})
        except httpx.HTTPError:
            pass

    if clear_credentials:
        path = token_path or TOKEN_FILE_PATH
        if path.is_file():
            path.unlink()
    else:
        for key in ("access_token", "refresh_token", "expires_at", "account_email", "account_name", "folder_id"):
            store.pop(key, None)
        if store:
            _write_token_store(store, token_path)
        else:
            path = token_path or TOKEN_FILE_PATH
            if path.is_file():
                path.unlink()

    return get_connection_status(token_path=token_path)


def _get_valid_access_token(token_path: Optional[Path] = None) -> str:
    store = _read_token_store(token_path)
    access_token = store.get("access_token")
    refresh_token = store.get("refresh_token")
    expires_at = float(store.get("expires_at") or 0.0)

    if not access_token and not refresh_token:
        raise GoogleDriveError(401, "尚未綁定 Google Drive，請先至「基本設定」完成綁定。")

    if access_token and time.time() < expires_at:
        return str(access_token)

    if not refresh_token:
        raise GoogleDriveError(401, "Google Drive 授權已過期，請至「基本設定」重新綁定。")

    cid, csec, _ = get_oauth_credentials(token_path)
    if not cid:
        raise GoogleDriveError(401, "缺少 Google OAuth 憑證，請至「設定 → 備份 / 還原」重新綁定。")

    refresh_form: dict[str, str] = {
        "client_id": cid,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    if csec:
        refresh_form["client_secret"] = csec

    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            res = client.post(
                GOOGLE_TOKEN_URL,
                data=refresh_form,
            )
    except httpx.HTTPError as exc:
        raise GoogleDriveError(502, f"更新 Google Drive 授權失敗：{exc}") from exc

    if res.status_code >= 400:
        raise GoogleDriveError(401, "Google Drive 授權已失效，請至「基本設定」解除並重新綁定。")

    token_data = res.json()
    new_access = token_data.get("access_token")
    if not new_access:
        raise GoogleDriveError(401, "無法取得新的 Google Drive Access Token，請重新綁定。")

    store["access_token"] = new_access
    expires_in = int(token_data.get("expires_in") or 3600)
    store["expires_at"] = time.time() + max(60, expires_in - 60)
    _write_token_store(store, token_path)
    return str(new_access)


def _ensure_backup_folder(client: httpx.Client, access_token: str, token_path: Optional[Path] = None) -> str:
    headers = {"Authorization": f"Bearer {access_token}"}
    store = _read_token_store(token_path)
    cached_folder_id = store.get("folder_id")

    if cached_folder_id:
        check_res = client.get(
            f"{DRIVE_API_BASE}/files/{cached_folder_id}",
            params={"fields": "id,trashed"},
            headers=headers,
        )
        if check_res.status_code == 200 and not check_res.json().get("trashed"):
            return str(cached_folder_id)

    search_res = client.get(
        f"{DRIVE_API_BASE}/files",
        params={
            "q": (
                f"mimeType='application/vnd.google-apps.folder' "
                f"and name='{BACKUP_FOLDER_NAME}' and trashed=false"
            ),
            "fields": "files(id,name)",
            "pageSize": 5,
        },
        headers=headers,
    )
    if search_res.status_code == 401:
        raise GoogleDriveError(401, "Google Drive 授權已過期，請至「基本設定」重新綁定。")
    if search_res.status_code >= 400:
        raise GoogleDriveError(502, f"查詢 Google Drive 備份資料夾失敗（HTTP {search_res.status_code}）。")

    files = (search_res.json() or {}).get("files") or []
    if files:
        folder_id = str(files[0]["id"])
    else:
        create_res = client.post(
            f"{DRIVE_API_BASE}/files",
            params={"fields": "id"},
            headers={**headers, "Content-Type": "application/json"},
            json={
                "name": BACKUP_FOLDER_NAME,
                "mimeType": "application/vnd.google-apps.folder",
            },
        )
        if create_res.status_code >= 400:
            raise GoogleDriveError(502, f"建立 Google Drive 備份資料夾失敗（HTTP {create_res.status_code}）。")
        folder_id = str(create_res.json()["id"])

    store["folder_id"] = folder_id
    _write_token_store(store, token_path)
    return folder_id


def upload_backup_to_drive(
    zip_bytes: bytes,
    filename: str,
    *,
    token_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Upload a .zip backup archive into the dedicated Google Drive backup folder."""
    access_token = _get_valid_access_token(token_path)
    headers = {"Authorization": f"Bearer {access_token}"}

    try:
        with httpx.Client(timeout=60.0) as client:
            folder_id = _ensure_backup_folder(client, access_token, token_path)
            metadata = {
                "name": filename,
                "parents": [folder_id],
                "mimeType": "application/zip",
            }
            boundary = f"vinyl_archive_{secrets.token_hex(12)}"
            body = (
                f"--{boundary}\r\n"
                f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
                f"{json.dumps(metadata, ensure_ascii=False)}\r\n"
                f"--{boundary}\r\n"
                f"Content-Type: application/zip\r\n\r\n"
            ).encode("utf-8") + zip_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

            upload_res = client.post(
                f"{DRIVE_UPLOAD_BASE}/files",
                params={
                    "uploadType": "multipart",
                    "fields": "id,name,size,modifiedTime,webViewLink",
                },
                headers={
                    **headers,
                    "Content-Type": f"multipart/related; boundary={boundary}",
                },
                content=body,
            )
    except GoogleDriveError:
        raise
    except httpx.HTTPError as exc:
        raise GoogleDriveError(502, f"上傳備份至 Google Drive 失敗：{exc}") from exc

    if upload_res.status_code == 401:
        raise GoogleDriveError(401, "Google Drive 授權已過期，請至「基本設定」重新綁定。")
    if upload_res.status_code >= 400:
        raise GoogleDriveError(502, f"Google Drive 上傳錯誤（HTTP {upload_res.status_code}）。")

    item = upload_res.json()
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or filename),
        "size": int(item.get("size") or len(zip_bytes)),
        "modified_time": item.get("modifiedTime"),
        "web_view_link": item.get("webViewLink"),
    }


def list_drive_backups(*, token_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """List .zip backups inside the dedicated Google Drive backup folder."""
    access_token = _get_valid_access_token(token_path)
    headers = {"Authorization": f"Bearer {access_token}"}

    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            folder_id = _ensure_backup_folder(client, access_token, token_path)
            res = client.get(
                f"{DRIVE_API_BASE}/files",
                params={
                    "q": f"'{folder_id}' in parents and trashed=false",
                    "orderBy": "modifiedTime desc",
                    "fields": "files(id,name,size,modifiedTime,webViewLink)",
                    "pageSize": 30,
                },
                headers=headers,
            )
    except GoogleDriveError:
        raise
    except httpx.HTTPError as exc:
        raise GoogleDriveError(502, f"讀取 Google Drive 備份清單失敗：{exc}") from exc

    if res.status_code == 401:
        raise GoogleDriveError(401, "Google Drive 授權已過期，請至「基本設定」重新綁定。")
    if res.status_code >= 400:
        raise GoogleDriveError(502, f"Google Drive 查詢失敗（HTTP {res.status_code}）。")

    items: list[dict[str, Any]] = []
    for f in (res.json() or {}).get("files") or []:
        name = str(f.get("name") or "")
        if not name.lower().endswith(".zip"):
            continue
        items.append(
            {
                "id": str(f.get("id") or ""),
                "name": name,
                "size": int(f.get("size") or 0),
                "modified_time": f.get("modifiedTime"),
                "web_view_link": f.get("webViewLink"),
            }
        )
    return items


def download_drive_backup(file_id: str, *, token_path: Optional[Path] = None) -> bytes:
    """Download raw .zip bytes for a specific Google Drive file_id."""
    clean_id = file_id.strip()
    if not clean_id:
        raise GoogleDriveError(400, "請選擇要還原的 Google Drive 備份檔案。")

    access_token = _get_valid_access_token(token_path)
    headers = {"Authorization": f"Bearer {access_token}"}

    try:
        with httpx.Client(timeout=60.0, follow_redirects=True) as client:
            res = client.get(
                f"{DRIVE_API_BASE}/files/{clean_id}",
                params={"alt": "media"},
                headers=headers,
            )
    except httpx.HTTPError as exc:
        raise GoogleDriveError(502, f"從 Google Drive 下載備份檔失敗：{exc}") from exc

    if res.status_code == 401:
        raise GoogleDriveError(401, "Google Drive 授權已過期，請至「基本設定」重新綁定。")
    if res.status_code == 404:
        raise GoogleDriveError(404, "在 Google Drive 找不到該備份檔案（可能已被刪除）。")
    if res.status_code >= 400:
        raise GoogleDriveError(502, f"Google Drive 下載錯誤（HTTP {res.status_code}）。")

    return res.content
