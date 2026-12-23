"""Pydantic request/response validation schemas for Crate API."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _strip_optional(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _strip_required(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("此欄位不可為空白")
    return stripped


class TrackBase(BaseModel):
    disc_no: int = Field(default=1, ge=1, description="碟片編號（多碟黑膠如 1, 2）")
    position: str = Field(..., min_length=1, description="面別與曲序（例如 A1, B2）")
    title: str = Field(..., min_length=1, description="曲目名稱")
    duration: Optional[str] = Field(default=None, description="曲目長度（例如 4:32）")

    @field_validator("position", "title")
    @classmethod
    def validate_required_text(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("duration")
    @classmethod
    def normalize_duration(cls, value: Optional[str]) -> Optional[str]:
        return _strip_optional(value)


class TrackCreate(TrackBase):
    """Schema for creating or replacing a track item."""


class TrackOut(TrackBase):
    id: int
    record_id: int

    model_config = ConfigDict(from_attributes=True)


class RecordBase(BaseModel):
    artist: str = Field(..., min_length=1, description="藝人或樂團名稱")
    artist_reading: Optional[str] = Field(default=None, description="藝人讀音／排序拼音（選填）")
    title: str = Field(..., min_length=1, description="專輯名稱")
    title_reading: Optional[str] = Field(default=None, description="專輯讀音／排序拼音（選填）")
    year: Optional[int] = Field(default=None, ge=1800, le=2100, description="發行年份")
    disc_count: int = Field(default=1, ge=1, description="碟片數量")
    format: Optional[str] = Field(default=None, description="格式（例如 LP, 2LP, 7\"）")
    label: Optional[str] = Field(default=None, description="唱片廠牌")
    catalog_no: Optional[str] = Field(default=None, description="目錄編號")
    barcode: Optional[str] = Field(default=None, description="條碼")
    country: Optional[str] = Field(default=None, description="發行國家／地區")
    edition: Optional[str] = Field(default=None, description="版次說明（例如 1st Press, Reissue）")
    location: Optional[str] = Field(default=None, description="實體存放層架位置（例如 A-2）")
    cover_path: Optional[str] = Field(default=None, description="本機封面相對路徑（例如 /covers/1.jpg）")
    media_condition: Optional[str] = Field(default=None, description="唱片本體狀況（例如 NM, VG+）")
    sleeve_condition: Optional[str] = Field(default=None, description="封套狀況（例如 NM, VG+）")
    is_sold: bool = Field(default=False, description="是否已售出（勾選時自動忽略實體存放層架位置）")
    purchase_date: Optional[str] = Field(default=None, description="購入日期（YYYY-MM-DD）")
    purchase_price: Optional[float] = Field(default=None, ge=0, description="購入價格")
    purchase_currency: Optional[str] = Field(default="TWD", description="購入幣別（預設 TWD）")
    purchase_platform: Optional[str] = Field(default=None, description="購入平台或店家")
    discogs_release_id: Optional[int] = Field(default=None, description="Discogs Release ID")
    notes: Optional[str] = Field(default=None, description="備註")

    @field_validator("artist", "title")
    @classmethod
    def validate_required_text(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator(
        "artist_reading",
        "title_reading",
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
        "purchase_date",
        "purchase_currency",
        "purchase_platform",
        "notes",
    )
    @classmethod
    def normalize_optional_text(cls, value: Optional[str]) -> Optional[str]:
        return _strip_optional(value)


class RecordCreate(RecordBase):
    """Schema for creating a vinyl record together with its tracks."""

    cover_url: Optional[str] = Field(
        default=None,
        description="外部封面圖網址（將自動下載壓縮存至 covers/）",
    )
    tracks: list[TrackCreate] = Field(default_factory=list, description="曲目列表")

    @field_validator("cover_url")
    @classmethod
    def normalize_cover_url(cls, value: Optional[str]) -> Optional[str]:
        return _strip_optional(value)


class RecordUpdate(RecordBase):
    """Schema for updating a vinyl record and optionally replacing its tracks."""

    cover_url: Optional[str] = Field(
        default=None,
        description="外部封面圖網址（將自動下載壓縮存至 covers/）",
    )
    tracks: Optional[list[TrackCreate]] = Field(
        default=None,
        description="若提供此欄位，將以新曲目清單完整替換原本曲目；省略則保留原曲目",
    )

    @field_validator("cover_url")
    @classmethod
    def normalize_cover_url(cls, value: Optional[str]) -> Optional[str]:
        return _strip_optional(value)


class RecordListItem(RecordBase):
    id: int
    track_count: int = Field(default=0, description="曲目數量")
    created_at: str
    updated_at: str

    model_config = ConfigDict(from_attributes=True)


class RecordDetail(RecordBase):
    id: int
    created_at: str
    updated_at: str
    tracks: list[TrackOut] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class FilterOptions(BaseModel):
    countries: list[str] = Field(default_factory=list)
    years: list[int] = Field(default_factory=list)
    platforms: list[str] = Field(default_factory=list)
    media_conditions: list[str] = Field(default_factory=list)


class FieldSuggestions(BaseModel):
    artists: list[str] = Field(default_factory=list)
    artist_readings: dict[str, str] = Field(default_factory=dict)
    artist_aliases: dict[str, list[str]] = Field(default_factory=dict)
    labels: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    formats: list[str] = Field(default_factory=list)
    editions: list[str] = Field(default_factory=list)
    platforms: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)


class MessageResponse(BaseModel):
    message: str


class BulkDeleteRequest(BaseModel):
    ids: list[int] = Field(..., min_length=1, description="要批次刪除的黑膠紀錄 ID 列表")


class BulkDeleteResponse(BaseModel):
    deleted_count: int
    message: str
    id: Optional[int] = None


SUPPORTED_CURRENCIES = ("TWD", "JPY", "USD", "EUR", "GBP")
SUPPORTED_THEMES = ("hmv", "tower", "diskunion", "recofan")
SUPPORTED_COLOR_MODES = ("light", "dark", "auto")
SUPPORTED_LANGUAGES = ("zh-TW", "en")
_LANGUAGE_CANONICAL_MAP = {lang.lower(): lang for lang in SUPPORTED_LANGUAGES}

DEFAULT_EXCHANGE_RATES: dict[str, float] = {
    "TWD": 1.0,
    "USD": 32.0,
    "JPY": 0.21,
    "EUR": 35.0,
    "GBP": 41.0,
}


class AppSettings(BaseModel):
    site_title: str = Field(default="Crate", min_length=1, max_length=60)
    theme: str = Field(default="hmv")
    color_mode: str = Field(default="light", description="外觀模式（light, dark, auto）")
    language: str = Field(default="zh-TW")
    display_currency: str = Field(default="TWD")
    exchange_rates: dict[str, float] = Field(
        default_factory=lambda: dict(DEFAULT_EXCHANGE_RATES)
    )
    rates_updated_at: Optional[str] = None
    auto_sync_artist_relations: bool = Field(
        default=True,
        description="從 Discogs 帶入唱片時是否自動同步藝人別名與關連詞",
    )


class AppSettingsUpdate(BaseModel):
    site_title: str = Field(..., min_length=1, max_length=60, description="資料庫名稱")
    theme: str = Field(default="hmv", description="介面主題（hmv, tower, diskunion, recofan）")
    color_mode: Optional[str] = Field(default=None, description="外觀模式（light, dark, auto）")
    language: str = Field(default="zh-TW", description="系統語言（zh-TW, en）")
    display_currency: str = Field(..., description="敗家總額幣別（TWD, JPY, USD, EUR, GBP）")
    exchange_rates: dict[str, float] = Field(
        default_factory=lambda: dict(DEFAULT_EXCHANGE_RATES),
        description="各幣別對 TWD 的換算匯率（1 單位外幣 = X TWD）",
    )
    auto_sync_artist_relations: Optional[bool] = Field(
        default=None,
        description="從 Discogs 帶入唱片時是否自動同步藝人別名與關連詞",
    )

    @field_validator("site_title")
    @classmethod
    def validate_site_title(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("theme")
    @classmethod
    def validate_theme(cls, value: str) -> str:
        code = value.strip().lower()
        if code not in SUPPORTED_THEMES:
            raise ValueError(f"不支援的主題：{code}（目前支援 {', '.join(SUPPORTED_THEMES)}）")
        return code

    @field_validator("color_mode")
    @classmethod
    def validate_color_mode(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        code = value.strip().lower()
        if code not in SUPPORTED_COLOR_MODES:
            raise ValueError(f"不支援的外觀模式：{code}（目前支援 {', '.join(SUPPORTED_COLOR_MODES)}）")
        return code

    @field_validator("language")
    @classmethod
    def validate_language(cls, value: str) -> str:
        canonical = _LANGUAGE_CANONICAL_MAP.get(value.strip().lower())
        if canonical is None:
            raise ValueError(f"不支援的語言：{value}（目前支援 {', '.join(SUPPORTED_LANGUAGES)}）")
        return canonical

    @field_validator("display_currency")
    @classmethod
    def validate_display_currency(cls, value: str) -> str:
        code = value.strip().upper()
        if code not in SUPPORTED_CURRENCIES:
            raise ValueError(f"不支援的幣別：{code}（目前支援 {', '.join(SUPPORTED_CURRENCIES)}）")
        return code

    @field_validator("exchange_rates")
    @classmethod
    def validate_exchange_rates(cls, rates: dict[str, float]) -> dict[str, float]:
        merged = dict(DEFAULT_EXCHANGE_RATES)
        for key, val in rates.items():
            code = key.strip().upper()
            if code in SUPPORTED_CURRENCIES:
                if val <= 0:
                    raise ValueError(f"{code} 匯率必須大於 0")
                merged[code] = float(val)
        merged["TWD"] = 1.0
        return merged


class SpendingSummary(BaseModel):
    held_count: int = Field(default=0, description="目前持有黑膠總張數（不含已售出）")
    priced_held_count: int = Field(default=0, description="有填寫購入金額的持有張數")
    unpriced_held_count: int = Field(default=0, description="尚未填寫購入金額的持有張數")
    sold_count: int = Field(default=0, description="已售出張數")
    display_currency: str = Field(default="TWD", description="目前顯示幣別")
    total_amount: float = Field(default=0.0, description="依設定匯率換算後的持有購入總額")
    breakdown_by_currency: dict[str, float] = Field(
        default_factory=dict,
        description="各原始幣別購入金額加總明細（不含已售出）",
    )


class DiscogsTokenStatus(BaseModel):
    configured: bool = False
    source: str = "none"
    token_preview: Optional[str] = None


class DiscogsTokenUpdate(BaseModel):
    token: str = Field(..., min_length=1, description="個人 Discogs Personal Access Token")

    @field_validator("token")
    @classmethod
    def validate_token(cls, value: str) -> str:
        return _strip_required(value)


class DiscogsSearchItem(BaseModel):
    id: int
    title: str
    year: Optional[int] = None
    country: Optional[str] = None
    label: Optional[str] = None
    catno: Optional[str] = None
    format: Optional[str] = None
    barcode: Optional[str] = None
    thumb: Optional[str] = None
    cover_image: Optional[str] = None


class DiscogsReleaseDetail(BaseModel):
    artist: str = ""
    title: str = ""
    year: Optional[int] = None
    disc_count: int = 1
    format: Optional[str] = None
    label: Optional[str] = None
    catalog_no: Optional[str] = None
    barcode: Optional[str] = None
    country: Optional[str] = None
    edition: Optional[str] = None
    discogs_release_id: Optional[int] = None
    discogs_artist_id: Optional[int] = None
    cover_url: Optional[str] = None
    tracks: list[TrackCreate] = Field(default_factory=list)


class BackupExportRequest(BaseModel):
    password: Optional[str] = Field(
        default=None,
        description="選填：1 至 8 碼英文字母（A-Z, a-z）或數字（0-9）加密密碼；留空則匯出未加密 .zip",
    )


class BackupRestoreResponse(BaseModel):
    message: str
    records_count: int
    covers_count: int


class GoogleDriveStatus(BaseModel):
    connected: bool = False
    has_credentials: bool = False
    credentials_source: str = "none"
    client_id_preview: Optional[str] = None
    account_email: Optional[str] = None
    account_name: Optional[str] = None
    folder_name: str = "Crate Backups"
    redirect_uri: str = "http://127.0.0.1:8000/api/gdrive/callback"


class GoogleDriveAuthRequest(BaseModel):
    client_id: Optional[str] = None
    client_secret: Optional[str] = None


class GoogleDriveAuthUrlResponse(BaseModel):
    auth_url: str
    redirect_uri: str


class GoogleDriveBackupFile(BaseModel):
    id: str
    name: str
    size: int = 0
    modified_time: Optional[str] = None
    web_view_link: Optional[str] = None


class GoogleDriveUploadResponse(GoogleDriveBackupFile):
    encrypted: bool = False
    message: str


class GoogleDriveRestoreRequest(BaseModel):
    file_id: str = Field(..., min_length=1)
    password: Optional[str] = None


class ArtistAliasCreate(BaseModel):
    artist_name: str = Field(..., min_length=1, description="主要藝人名稱（例如 Yellow Magic Orchestra）")
    alias: str = Field(..., min_length=1, description="別名、縮寫或譯名（例如 YMO、坂本龍一）")

    @field_validator("artist_name", "alias")
    @classmethod
    def validate_text(cls, value: str) -> str:
        return _strip_required(value)


class ArtistAliasOut(BaseModel):
    id: int
    artist_name: str
    alias: str
    source: str
    created_at: str


class ArtistRelationCreate(BaseModel):
    source_artist: str = Field(..., min_length=1, description="團體或藝人 A")
    target_artist: str = Field(..., min_length=1, description="成員或藝人 B")
    relation_type: str = Field(default="member", description="關聯類型：member（團體↔成員）或 related（關聯合作）")

    @field_validator("source_artist", "target_artist")
    @classmethod
    def validate_artist(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("relation_type")
    @classmethod
    def validate_relation_type(cls, value: str) -> str:
        cleaned = value.strip().lower()
        return cleaned if cleaned in ("member", "related") else "related"


class ArtistRelationOut(BaseModel):
    id: int
    source_artist: str
    target_artist: str
    relation_type: str
    source: str
    created_at: str


class ArtistGraphResponse(BaseModel):
    collection_artists: list[str] = Field(default_factory=list)
    unsynced_artists: list[str] = Field(default_factory=list)
    aliases: list[ArtistAliasOut] = Field(default_factory=list)
    relations: list[ArtistRelationOut] = Field(default_factory=list)


class ArtistSyncRequest(BaseModel):
    artist_name: Optional[str] = None
    discogs_artist_id: Optional[int] = None
    sync_all: bool = False
    force: bool = False


class ArtistSyncResponse(BaseModel):
    synced_artists: list[str] = Field(default_factory=list)
    failed_artists: list[str] = Field(default_factory=list)
    aliases_added: int = 0
    relations_added: int = 0
    rate_limit_remaining: Optional[int] = None
    message: str


class RelatedRecordItem(RecordListItem):
    match_kind: str = Field(default="related_artist", description="same_artist（同藝人／別名）或 related_artist（關聯團體／成員）")
    relation_type: Optional[str] = None


class RecordRelatedResponse(BaseModel):
    artist: str
    aliases: list[str] = Field(default_factory=list)
    related_artists: list[str] = Field(default_factory=list)
    related_records: list[RelatedRecordItem] = Field(default_factory=list)


class AuthStatusResponse(BaseModel):
    enabled: bool
    authenticated: bool


class AuthLoginRequest(BaseModel):
    password: str = Field(..., min_length=1, description="存取密碼")
