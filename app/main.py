"""FastAPI application entry point, CORS setup, and REST API routes."""

from __future__ import annotations

from contextlib import asynccontextmanager
import html
import json
import sqlite3
from typing import Callable, Iterator, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import auth, backup, crud, discogs, gdrive, images, rates
from app.database import COVERS_DIR, ENV_PATH, STATIC_DIR, get_db, init_db
from app.schemas import (
    AppSettings,
    AppSettingsUpdate,
    ArtistAliasCreate,
    ArtistAliasOut,
    ArtistGraphResponse,
    ArtistRelationCreate,
    ArtistRelationOut,
    ArtistSyncRequest,
    ArtistSyncResponse,
    AuthLoginRequest,
    AuthStatusResponse,
    BackupExportRequest,
    BackupRestoreResponse,
    BulkDeleteRequest,
    BulkDeleteResponse,
    DiscogsReleaseDetail,
    DiscogsSearchItem,
    DiscogsTokenStatus,
    DiscogsTokenUpdate,
    FieldSuggestions,
    FilterOptions,
    GoogleDriveAuthRequest,
    GoogleDriveAuthUrlResponse,
    GoogleDriveBackupFile,
    GoogleDriveRestoreRequest,
    GoogleDriveStatus,
    GoogleDriveUploadResponse,
    MessageResponse,
    RecordCreate,
    RecordDetail,
    RecordListItem,
    RecordRelatedResponse,
    RecordUpdate,
    SpendingSummary,
)

load_dotenv(dotenv_path=ENV_PATH, override=False)
load_dotenv(override=False)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(
    title="Crate API",
    description="Crate 黑膠唱片資料庫後端 REST API",
    version="1.0.0",
    lifespan=lifespan,
)

@app.middleware("http")
async def access_password_middleware(request: Request, call_next):
    if (
        request.method != "OPTIONS"
        and auth.is_auth_enabled()
        and not auth.is_public_path(request.url.path)
        and not auth.is_request_authenticated(request)
    ):
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "請先輸入存取密碼登入"},
        )
    return await call_next(request)


# 開發階段允許所有來源以利本機與跨端前端串接；
# 正式部署時建議將 allow_origins 收斂為指定網域清單（例如 ["http://127.0.0.1:8000"]）。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health", tags=["System"], summary="健康檢查（供 Docker HEALTHCHECK 使用）")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/auth/status", response_model=AuthStatusResponse, tags=["Auth"], summary="取得存取密碼鎖狀態")
def get_auth_status(request: Request) -> AuthStatusResponse:
    return AuthStatusResponse(
        enabled=auth.is_auth_enabled(),
        authenticated=auth.is_request_authenticated(request),
    )


@app.post("/api/auth/login", response_model=AuthStatusResponse, tags=["Auth"], summary="使用存取密碼登入")
def auth_login(payload: AuthLoginRequest, request: Request, response: Response) -> AuthStatusResponse:
    if not auth.is_auth_enabled():
        return AuthStatusResponse(enabled=False, authenticated=True)

    client_ip = auth.get_client_ip(request)
    if auth.is_rate_limited(client_ip):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="密碼錯誤次數過多，請於 5 分鐘後再試。",
        )

    if not auth.verify_password(payload.password):
        auth.record_failed_attempt(client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="存取密碼錯誤，請重新輸入。",
        )

    auth.clear_failed_attempts(client_ip)
    auth.set_auth_cookie(response, request)
    return AuthStatusResponse(enabled=True, authenticated=True)


@app.post("/api/auth/logout", response_model=AuthStatusResponse, tags=["Auth"], summary="登出目前裝置")
def auth_logout(response: Response) -> AuthStatusResponse:
    auth.clear_auth_cookie(response)
    return AuthStatusResponse(enabled=auth.is_auth_enabled(), authenticated=not auth.is_auth_enabled())


def get_db_connection() -> Iterator[sqlite3.Connection]:
    """FastAPI dependency yielding a SQLite connection per request."""
    with get_db() as conn:
        yield conn


@app.get(
    "/api/records/filters",
    response_model=FilterOptions,
    tags=["Records"],
    summary="取得篩選選單選項",
)
def read_filter_options(
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> FilterOptions:
    return FilterOptions(**crud.get_filter_options(conn))


@app.get(
    "/api/records/suggestions",
    response_model=FieldSuggestions,
    tags=["Records"],
    summary="取得表單欄位自動完成建議（資料庫既有值）",
)
def read_field_suggestions(
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> FieldSuggestions:
    return FieldSuggestions(**crud.get_field_suggestions(conn))


@app.get(
    "/api/records",
    response_model=list[RecordListItem],
    tags=["Records"],
    summary="取得黑膠列表（支援搜尋、篩選與排序）",
)
def read_records(
    q: Optional[str] = Query(
        default=None,
        description="關鍵字搜尋（藝人、別名、專輯、目錄編號、條碼、存放位置、曲目名稱）",
    ),
    include_related: bool = Query(
        default=False,
        description="搜尋時是否連帶展開關聯藝人（團體 ↔ 成員／關聯合作）",
    ),
    country: Optional[str] = Query(default=None, description="依發行國家篩選"),
    year: Optional[int] = Query(default=None, description="依發行年份篩選"),
    media_condition: Optional[str] = Query(default=None, description="依唱片狀況篩選"),
    purchase_platform: Optional[str] = Query(default=None, description="依購入平台篩選"),
    is_sold: Optional[bool] = Query(
        default=None,
        description="依已售出狀態篩選（true=僅已售出，false=僅持有中）",
    ),
    missing_price: Optional[bool] = Query(
        default=None,
        description="是否只篩選尚未填入購入金額的持有中唱片（true=未填金額且未售出）",
    ),
    missing_location: Optional[bool] = Query(
        default=None,
        description="是否只篩選尚未填寫擺放層架的持有中唱片（true=未入庫且未售出）",
    ),
    sort: str = Query(
        default="created_desc",
        description=(
            "排序方式：created_desc, created_asc, updated_desc, artist_asc, artist_desc, "
            "title_asc, title_desc, year_desc, year_asc, location_asc, location_desc, "
            "purchase_date_desc, purchase_date_asc, price_desc, price_asc"
        ),
    ),
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> list[RecordListItem]:
    rows = crud.list_records(
        conn,
        q=q,
        include_related=include_related,
        country=country,
        year=year,
        media_condition=media_condition,
        purchase_platform=purchase_platform,
        is_sold=is_sold,
        missing_price=missing_price,
        missing_location=missing_location,
        sort=sort,
    )
    return [RecordListItem(**row) for row in rows]


@app.get(
    "/api/records/{record_id}/related",
    response_model=RecordRelatedResponse,
    tags=["Records"],
    summary="取得此黑膠藝人的別名、關聯藝人與館內相關收藏",
)
def read_record_related(
    record_id: int,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> RecordRelatedResponse:
    result = crud.get_related_records_for_record(conn, record_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"找不到編號 {record_id} 的黑膠紀錄",
        )
    return RecordRelatedResponse(**result)


@app.get(
    "/api/records/{record_id}",
    response_model=RecordDetail,
    tags=["Records"],
    summary="取得單筆黑膠詳情與曲目",
)
def read_record(
    record_id: int,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> RecordDetail:
    record = crud.get_record(conn, record_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"找不到 ID 為 {record_id} 的黑膠紀錄",
        )
    return RecordDetail(**record)


@app.post(
    "/api/records",
    response_model=RecordDetail,
    status_code=status.HTTP_201_CREATED,
    tags=["Records"],
    summary="新增黑膠與曲目",
)
def create_record(
    payload: RecordCreate,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> RecordDetail:
    record = crud.create_record(conn, payload)
    if payload.cover_url:
        saved_cover = images.download_and_save_cover(
            payload.cover_url,
            record["id"],
            user_agent=discogs.get_discogs_user_agent(),
        )
        if saved_cover:
            updated = crud.update_cover_path(conn, record["id"], saved_cover)
            if updated is not None:
                record = updated
    return RecordDetail(**record)


@app.put(
    "/api/records/{record_id}",
    response_model=RecordDetail,
    tags=["Records"],
    summary="更新黑膠資料與曲目",
)
def update_record(
    record_id: int,
    payload: RecordUpdate,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> RecordDetail:
    record = crud.update_record(conn, record_id, payload)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"找不到 ID 為 {record_id} 的黑膠紀錄",
        )
    if payload.cover_url:
        saved_cover = images.download_and_save_cover(
            payload.cover_url,
            record_id,
            user_agent=discogs.get_discogs_user_agent(),
        )
        if saved_cover:
            updated = crud.update_cover_path(conn, record_id, saved_cover)
            if updated is not None:
                record = updated
    return RecordDetail(**record)


@app.post(
    "/api/records/{record_id}/cover",
    response_model=RecordDetail,
    tags=["Records"],
    summary="上傳本機封面圖檔（自動縮圖與壓縮）",
)
async def upload_record_cover(
    record_id: int,
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> RecordDetail:
    existing = crud.get_record(conn, record_id)
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"找不到 ID 為 {record_id} 的黑膠紀錄",
        )

    image_bytes = await file.read()
    try:
        saved_cover = images.process_and_save_cover(image_bytes, record_id)
    except images.InvalidImageError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    updated = crud.update_cover_path(conn, record_id, saved_cover)
    assert updated is not None
    return RecordDetail(**updated)


@app.post(
    "/api/records/bulk-delete",
    response_model=BulkDeleteResponse,
    tags=["Records"],
    summary="批次刪除多筆黑膠紀錄（連帶刪除曲目與本機封面圖）",
)
def bulk_delete_records(
    payload: BulkDeleteRequest,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> BulkDeleteResponse:
    deleted_count = crud.delete_records_bulk(conn, payload.ids)
    return BulkDeleteResponse(
        deleted_count=deleted_count,
        message=f"已刪除 {deleted_count} 筆黑膠紀錄",
    )


@app.delete(
    "/api/records/{record_id}",
    response_model=MessageResponse,
    tags=["Records"],
    summary="刪除黑膠（同步清除曲目與本機封面圖）",
)
def delete_record(
    record_id: int,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> MessageResponse:
    deleted = crud.delete_record(conn, record_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"找不到 ID 為 {record_id} 的黑膠紀錄",
        )
    return MessageResponse(message="已刪除黑膠紀錄", id=record_id)


@app.get(
    "/api/settings",
    response_model=AppSettings,
    tags=["Settings"],
    summary="取得基本設定（頁首名稱、顯示幣別與匯率表）",
)
def read_settings(
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> AppSettings:
    return AppSettings(**crud.get_app_settings(conn))


@app.put(
    "/api/settings",
    response_model=AppSettings,
    tags=["Settings"],
    summary="更新基本設定（頁首名稱、顯示幣別與匯率表）",
)
def save_settings(
    payload: AppSettingsUpdate,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> AppSettings:
    return AppSettings(**crud.update_app_settings(conn, payload))


@app.post(
    "/api/settings/refresh-rates",
    response_model=AppSettings,
    tags=["Settings"],
    summary="從公開匯率 API 更新最新參考匯率（對 TWD）",
)
def refresh_exchange_rates(
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> AppSettings:
    try:
        latest_rates, updated_at = rates.fetch_latest_rates_to_twd()
    except rates.ExchangeRateAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    current = crud.get_app_settings(conn)
    updated_payload = AppSettingsUpdate(
        site_title=current["site_title"],
        theme=current["theme"],
        language=current["language"],
        display_currency=current["display_currency"],
        exchange_rates=latest_rates,
    )
    saved = crud.update_app_settings(conn, updated_payload, rates_updated_at=updated_at)
    return AppSettings(**saved)


@app.get(
    "/api/discogs/token-status",
    response_model=DiscogsTokenStatus,
    tags=["Discogs"],
    summary="取得 Discogs API Token 設定狀態（不回傳完整金鑰）",
)
def read_discogs_token_status() -> DiscogsTokenStatus:
    return DiscogsTokenStatus(**discogs.get_discogs_token_status())


@app.put(
    "/api/discogs/token",
    response_model=DiscogsTokenStatus,
    tags=["Discogs"],
    summary="儲存個人 Discogs Personal Access Token 至本機私密檔",
)
def update_discogs_token(payload: DiscogsTokenUpdate) -> DiscogsTokenStatus:
    try:
        status_dict = discogs.save_discogs_token(payload.token)
    except discogs.DiscogsAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return DiscogsTokenStatus(**status_dict)


@app.delete(
    "/api/discogs/token",
    response_model=DiscogsTokenStatus,
    tags=["Discogs"],
    summary="清除設定頁已儲存的 Discogs API Token",
)
def delete_discogs_token() -> DiscogsTokenStatus:
    return DiscogsTokenStatus(**discogs.clear_discogs_token())


@app.get(
    "/api/discogs/search",
    response_model=list[DiscogsSearchItem],
    tags=["Discogs"],
    summary="透過後端代理搜尋 Discogs 黑膠壓片版本",
)
def discogs_search(
    q: str = Query(..., min_length=1, description="條碼（12-13碼）、目錄編號或關鍵字"),
) -> list[DiscogsSearchItem]:
    try:
        items = discogs.search_releases(q)
    except discogs.DiscogsAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return [DiscogsSearchItem(**item) for item in items]


@app.get(
    "/api/discogs/releases/{release_id}",
    response_model=DiscogsReleaseDetail,
    tags=["Discogs"],
    summary="取得單筆 Discogs Release 詳情並轉換為本專案格式（同步寫入藝人別名與關聯）",
)
def discogs_release_detail(
    release_id: int,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> DiscogsReleaseDetail:
    try:
        detail = discogs.get_release_detail(release_id)
    except discogs.DiscogsAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    # Best-effort auto-sync: pull artist aliases & members/groups from Discogs if enabled in Settings
    auto_sync_enabled = bool(crud.get_app_settings(conn).get("auto_sync_artist_relations", True))
    artist_name = str(detail.get("artist") or "").strip()
    discogs_artist_id = detail.get("discogs_artist_id")
    if auto_sync_enabled and artist_name and discogs_artist_id:
        try:
            graph_data = discogs.fetch_artist_graph(
                artist_name,
                discogs_artist_id=discogs_artist_id,
            )
            crud.save_discogs_artist_graph(conn, graph_data)
        except Exception:
            # Never fail release lookup if artist graph sync encounters rate limit / network issue
            pass

    return DiscogsReleaseDetail(**detail)


@app.get(
    "/api/artists/graph",
    response_model=ArtistGraphResponse,
    tags=["Artists"],
    summary="取得館內所有藝人、同義別名與團體／成員關聯表",
)
def read_artist_graph(
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> ArtistGraphResponse:
    return ArtistGraphResponse(**crud.list_artist_graph(conn))


@app.post(
    "/api/artists/aliases",
    response_model=ArtistAliasOut,
    status_code=status.HTTP_201_CREATED,
    tags=["Artists"],
    summary="手動新增藝人別名／縮寫／譯名（Scheme A 本機備案）",
)
def create_artist_alias(
    payload: ArtistAliasCreate,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> ArtistAliasOut:
    try:
        item = crud.create_artist_alias(conn, payload, source="manual")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ArtistAliasOut(**item)


@app.delete(
    "/api/artists/aliases/{alias_id}",
    response_model=MessageResponse,
    tags=["Artists"],
    summary="刪除指定的藝人別名",
)
def remove_artist_alias(
    alias_id: int,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> MessageResponse:
    if not crud.delete_artist_alias(conn, alias_id):
        raise HTTPException(status_code=404, detail="找不到指定的別名項目")
    return MessageResponse(message="已刪除藝人別名")


@app.post(
    "/api/artists/relations",
    response_model=ArtistRelationOut,
    status_code=status.HTTP_201_CREATED,
    tags=["Artists"],
    summary="手動新增團體 ↔ 成員／關聯藝人（Scheme A 本機備案）",
)
def create_artist_relation(
    payload: ArtistRelationCreate,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> ArtistRelationOut:
    try:
        item = crud.create_artist_relation(conn, payload, source="manual")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ArtistRelationOut(**item)


@app.delete(
    "/api/artists/relations/{relation_id}",
    response_model=MessageResponse,
    tags=["Artists"],
    summary="刪除指定的藝人關聯",
)
def remove_artist_relation(
    relation_id: int,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> MessageResponse:
    if not crud.delete_artist_relation(conn, relation_id):
        raise HTTPException(status_code=404, detail="找不到指定的藝人關聯")
    return MessageResponse(message="已刪除藝人關聯")


@app.post(
    "/api/artists/sync-discogs",
    response_model=ArtistSyncResponse,
    tags=["Artists"],
    summary="從 Discogs Artist API 自動同步單一藝人或館內全部藝人的別名與團體／成員關聯（Scheme B）",
)
def sync_artists_from_discogs(
    payload: ArtistSyncRequest,
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> ArtistSyncResponse:
    targets: list[tuple[str, Optional[int]]] = []
    if payload.sync_all:
        graph_info = crud.list_artist_graph(conn)
        artists = graph_info["collection_artists"] if payload.force else graph_info["unsynced_artists"]
        if not artists:
            return ArtistSyncResponse(
                rate_limit_remaining=discogs.get_last_ratelimit_remaining(),
                message="目前館內所有藝人皆已完成同步。" if graph_info["collection_artists"] else "目前館內尚無任何藝人可同步。",
            )
        targets = [(name, None) for name in artists]
    else:
        name = (payload.artist_name or "").strip()
        if not name and payload.discogs_artist_id is None:
            raise HTTPException(status_code=400, detail="請指定藝人名稱或啟用同步館內全部藝人。")
        targets = [(name, payload.discogs_artist_id)]

    synced: list[str] = []
    failed: list[str] = []
    total_aliases = 0
    total_relations = 0

    for artist_name, artist_id in targets:
        try:
            graph_data = discogs.fetch_artist_graph(artist_name, discogs_artist_id=artist_id)
            a_added, r_added = crud.save_discogs_artist_graph(conn, graph_data)
            if artist_name:
                crud.mark_artist_discogs_synced(conn, artist_name)
            synced.append(graph_data.get("artist_name") or artist_name)
            total_aliases += a_added
            total_relations += r_added
        except discogs.DiscogsAPIError as exc:
            if exc.status_code == 404 and artist_name:
                # Artist genuinely not matched on Discogs; mark as attempted so batch resume doesn't loop
                crud.mark_artist_discogs_synced(conn, artist_name)
            if not payload.sync_all:
                headers = {"Retry-After": str(exc.retry_after)} if exc.status_code == 429 and exc.retry_after else None
                raise HTTPException(status_code=exc.status_code, detail=exc.message, headers=headers) from exc
            failed.append(artist_name)
            if exc.status_code in (401, 429, 503):
                # Stop batch immediately on auth failure or rate limit instead of hammering Discogs
                break

    msg = f"已同步 {len(synced)} 位藝人：新增 {total_aliases} 筆別名、{total_relations} 筆關聯"
    if failed:
        msg += f"（{len(failed)} 位未完成或未匹配，可稍後繼續或手動補上）"

    return ArtistSyncResponse(
        synced_artists=synced,
        failed_artists=failed,
        aliases_added=total_aliases,
        relations_added=total_relations,
        rate_limit_remaining=discogs.get_last_ratelimit_remaining(),
        message=msg,
    )


@app.get(
    "/api/backup/export",
    tags=["Backup"],
    summary="匯出未加密 .zip 備份檔（含 vinyl.db 與 covers/）",
)
def export_backup_get() -> Response:
    try:
        zip_bytes, filename = backup.create_backup_zip()
    except backup.BackupError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post(
    "/api/backup/export",
    tags=["Backup"],
    summary="匯出 .zip 備份檔（支援選填 1-8 碼英數加密密碼）",
)
def export_backup_post(payload: BackupExportRequest) -> Response:
    try:
        zip_bytes, filename = backup.create_backup_zip(password=payload.password)
    except backup.BackupError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post(
    "/api/backup/import",
    response_model=BackupRestoreResponse,
    tags=["Backup"],
    summary="上傳 .zip 備份檔還原資料庫與封面圖（支援密碼解密）",
)
async def import_backup(
    file: UploadFile = File(...),
    password: Optional[str] = Form(default=None),
) -> BackupRestoreResponse:
    zip_bytes = await file.read()
    try:
        result = backup.restore_backup_zip(zip_bytes, password=password)
    except backup.BackupError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return BackupRestoreResponse(**result)


def _build_gdrive_redirect_uri(request: Request) -> str:
    fwd_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    fwd_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    if fwd_proto and fwd_host:
        return f"{fwd_proto}://{fwd_host}/api/gdrive/callback"
    base = str(request.base_url).rstrip("/")
    return f"{base}/api/gdrive/callback"


@app.get(
    "/api/gdrive/status",
    response_model=GoogleDriveStatus,
    tags=["Google Drive"],
    summary="取得 Google Drive 綁定狀態",
)
def gdrive_status(request: Request) -> GoogleDriveStatus:
    return GoogleDriveStatus(
        **gdrive.get_connection_status(redirect_uri=_build_gdrive_redirect_uri(request))
    )


@app.post(
    "/api/gdrive/credentials",
    response_model=GoogleDriveStatus,
    tags=["Google Drive"],
    summary="儲存自訂 Google OAuth Client ID 與 Secret（不立即發起登入）",
)
def gdrive_save_credentials(
    payload: GoogleDriveAuthRequest,
    request: Request,
) -> GoogleDriveStatus:
    try:
        gdrive.save_oauth_credentials(
            client_id=payload.client_id or "",
            client_secret=payload.client_secret,
        )
    except gdrive.GoogleDriveError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return GoogleDriveStatus(
        **gdrive.get_connection_status(redirect_uri=_build_gdrive_redirect_uri(request))
    )


@app.post(
    "/api/gdrive/auth-url",
    response_model=GoogleDriveAuthUrlResponse,
    tags=["Google Drive"],
    summary="儲存 OAuth 設定（選填）並產生 Google Drive 授權網址",
)
def gdrive_auth_url(
    payload: GoogleDriveAuthRequest,
    request: Request,
) -> GoogleDriveAuthUrlResponse:
    redirect_uri = _build_gdrive_redirect_uri(request)
    try:
        url = gdrive.build_auth_url(
            redirect_uri=redirect_uri,
            client_id=payload.client_id,
            client_secret=payload.client_secret,
        )
    except gdrive.GoogleDriveError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return GoogleDriveAuthUrlResponse(auth_url=url, redirect_uri=redirect_uri)


_desktop_focus_callback: Optional[Callable[[], bool]] = None


def register_desktop_focus_callback(cb: Optional[Callable[[], bool]]) -> None:
    """Register a callback to bring the standalone desktop window back to the foreground."""
    global _desktop_focus_callback
    _desktop_focus_callback = cb


def _focus_desktop_window() -> bool:
    if _desktop_focus_callback is None:
        return False
    try:
        return bool(_desktop_focus_callback())
    except Exception:
        return False


@app.post("/api/desktop/focus", include_in_schema=False)
def focus_desktop_window_endpoint() -> JSONResponse:
    return JSONResponse({"ok": True, "focused": _focus_desktop_window()})


@app.get(
    "/api/gdrive/callback",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def gdrive_callback(
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
) -> HTMLResponse:
    ok = False
    message = ""
    if error:
        message = f"使用者取消或拒絕授權（{error}）"
    elif not code or not state:
        message = "缺少授權參數，請重新從設定發起綁定。"
    else:
        try:
            info = gdrive.complete_oauth_callback(code=code, state_token=state)
            ok = True
            email = info.get("account_email") or "Google Drive"
            message = f"已成功綁定 {email}"
        except gdrive.GoogleDriveError as exc:
            message = exc.message

    is_desktop_mode = _desktop_focus_callback is not None
    if is_desktop_mode:
        _focus_desktop_window()

    safe_msg = html.escape(message)
    payload_json = json.dumps({"type": "gdrive-auth-complete", "ok": ok, "message": message})
    accent = "#059669" if ok else "#dc2626"
    heading = "Google Drive 綁定成功" if ok else "Google Drive 綁定失敗"

    if is_desktop_mode:
        action_html = """
    <p style="color:#78716c;font-size:13px;line-height:1.6;margin:0 0 18px 0;">已自動切回 Crate 桌面視窗並同步連線狀態，你可以直接關閉此瀏覽器分頁。</p>
    <div style="display:flex;gap:10px;justify-content:center;flex-wrap:wrap;">
      <button type="button" id="btn-focus-desktop" style="padding:10px 18px;background:#1c1917;color:#fff;border:none;border-radius:10px;font-size:14px;font-weight:600;cursor:pointer;">切回 Crate 視窗</button>
      <button type="button" id="btn-close-tab" style="padding:10px 16px;background:#f5f5f4;color:#44403c;border:1px solid #d6d3d1;border-radius:10px;font-size:14px;font-weight:500;cursor:pointer;">關閉此分頁</button>
    </div>
    <p id="close-hint" style="display:none;color:#a8a29e;font-size:12px;margin:12px 0 0 0;">若瀏覽器阻擋自動關閉分頁，請手動按 Cmd+W（Windows 為 Ctrl+W）關閉即可。</p>"""
        script_html = """
    const focusDesktop = () => fetch('/api/desktop/focus', { method: 'POST' }).catch(() => {});
    document.getElementById('btn-focus-desktop')?.addEventListener('click', () => {
      focusDesktop();
      window.close();
    });
    document.getElementById('btn-close-tab')?.addEventListener('click', () => {
      focusDesktop();
      window.close();
      setTimeout(() => {
        const hint = document.getElementById('close-hint');
        if (hint) hint.style.display = 'block';
      }, 250);
    });"""
    else:
        action_html = """
    <p id="desktop-hint" style="display:none;color:#78716c;font-size:12px;line-height:1.5;margin:0 0 16px 0;">授權完成，可點下方按鈕回到 Crate。</p>
    <a href="/" style="display:inline-block;padding:10px 18px;background:#1c1917;color:#fff;text-decoration:none;border-radius:10px;font-size:14px;font-weight:600;">返回 Crate</a>"""
        script_html = f"""
    if (window.opener && !window.opener.closed) {{
      window.opener.postMessage({payload_json}, window.location.origin);
      setTimeout(() => window.close(), 1200);
    }} else {{
      const hint = document.getElementById('desktop-hint');
      if (hint) hint.style.display = 'block';
    }}"""

    return HTMLResponse(
        f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head><meta charset="UTF-8"><title>{heading}</title></head>
<body style="font-family:system-ui,-apple-system,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;background:#f5f5f4;margin:0;">
  <div style="background:#fff;padding:28px 32px;border-radius:16px;box-shadow:0 10px 30px rgba(0,0,0,.08);max-width:440px;text-align:center;">
    <h2 style="color:{accent};margin:0 0 10px 0;">{heading}</h2>
    <p style="color:#44403c;font-size:14px;line-height:1.6;margin:0 0 10px 0;">{safe_msg}</p>{action_html}
  </div>
  <script>{script_html}
  </script>
</body>
</html>"""
    )


@app.post(
    "/api/gdrive/disconnect",
    response_model=GoogleDriveStatus,
    tags=["Google Drive"],
    summary="解除 Google Drive 綁定",
)
def gdrive_disconnect(
    request: Request,
    clear_credentials: bool = Query(default=False, description="是否同時清除已儲存的 OAuth Client ID / Secret"),
) -> GoogleDriveStatus:
    status_dict = gdrive.disconnect_google_drive(clear_credentials=clear_credentials)
    status_dict["redirect_uri"] = _build_gdrive_redirect_uri(request)
    return GoogleDriveStatus(**status_dict)


@app.get(
    "/api/gdrive/backups",
    response_model=list[GoogleDriveBackupFile],
    tags=["Google Drive"],
    summary="列出 Google Drive 專用資料夾中的 .zip 備份檔",
)
def gdrive_list_backups() -> list[GoogleDriveBackupFile]:
    try:
        items = gdrive.list_drive_backups()
    except gdrive.GoogleDriveError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return [GoogleDriveBackupFile(**item) for item in items]


@app.post(
    "/api/gdrive/backup/upload",
    response_model=GoogleDriveUploadResponse,
    tags=["Google Drive"],
    summary="打包 .zip（支援選填 1-8 碼密碼）並直接上傳至 Google Drive",
)
def gdrive_upload_backup(payload: BackupExportRequest) -> GoogleDriveUploadResponse:
    try:
        zip_bytes, filename = backup.create_backup_zip(password=payload.password)
        uploaded = gdrive.upload_backup_to_drive(zip_bytes, filename)
    except backup.BackupError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except gdrive.GoogleDriveError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    encrypted = bool(payload.password and payload.password.strip())
    return GoogleDriveUploadResponse(
        **uploaded,
        encrypted=encrypted,
        message=f"已上傳備份至 Google Drive：{uploaded['name']}",
    )


@app.post(
    "/api/gdrive/backup/restore",
    response_model=BackupRestoreResponse,
    tags=["Google Drive"],
    summary="從 Google Drive 下載指定備份檔並還原至本機（支援密碼解密）",
)
def gdrive_restore_backup(payload: GoogleDriveRestoreRequest) -> BackupRestoreResponse:
    try:
        zip_bytes = gdrive.download_drive_backup(payload.file_id)
        result = backup.restore_backup_zip(zip_bytes, password=payload.password)
    except gdrive.GoogleDriveError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except backup.BackupError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return BackupRestoreResponse(**result)


@app.get(
    "/api/stats/spending",
    response_model=SpendingSummary,
    tags=["Stats"],
    summary="計算目前持有黑膠之敗家總額與各幣別明細",
)
def read_spending_summary(
    conn: sqlite3.Connection = Depends(get_db_connection),
) -> SpendingSummary:
    return SpendingSummary(**crud.get_spending_summary(conn))


COVERS_DIR.mkdir(parents=True, exist_ok=True)
if not STATIC_DIR.exists():
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/covers", StaticFiles(directory=str(COVERS_DIR)), name="covers")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/manifest.webmanifest", include_in_schema=False)
def serve_manifest():
    manifest_file = STATIC_DIR / "manifest.webmanifest"
    if manifest_file.is_file():
        return FileResponse(manifest_file, media_type="application/manifest+json")
    raise HTTPException(status_code=404, detail="Manifest not found")


@app.get("/apple-touch-icon.png", include_in_schema=False)
def serve_apple_touch_icon():
    icon_file = STATIC_DIR / "icons" / "apple-touch-icon.png"
    if icon_file.is_file():
        return FileResponse(icon_file, media_type="image/png")
    raise HTTPException(status_code=404, detail="Icon not found")


@app.get("/", include_in_schema=False)
def serve_index():
    index_file = STATIC_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(
            index_file,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )
    return JSONResponse(
        {
            "name": "Crate API",
            "status": "ok",
            "docs": "/docs",
            "endpoints": {
                "records": "/api/records",
                "filters": "/api/records/filters",
            },
        }
    )
