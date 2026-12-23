"""ZIP backup export (with optional 1-8 alphanumeric password) and safe restore."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import struct
import tempfile
from typing import Optional
import zipfile
import zlib

from app.database import COVERS_DIR, DB_PATH, get_db, init_db

PASSWORD_RE = re.compile(r"^[A-Za-z0-9]{1,8}$")
MAX_BACKUP_BYTES = 200 * 1024 * 1024  # 200 MB safety cap
ALLOWED_COVER_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


class BackupError(Exception):
    """Structured error for backup export / import failures."""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        password_required: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.password_required = password_required


def validate_backup_password(password: Optional[str]) -> Optional[str]:
    """Validate optional backup password: None/empty -> unencrypted; else 1-8 ASCII alnum."""
    if password is None:
        return None
    cleaned = password.strip()
    if not cleaned:
        return None
    if not PASSWORD_RE.fullmatch(cleaned):
        raise BackupError(
            400,
            "備份密碼格式錯誤：僅允許 1 至 8 碼英文字母（A-Z, a-z）或數字（0-9）。",
        )
    return cleaned


# ---------------------------------------------------------------------------
# Standard PKWARE ZipCrypto writer (zero external dependencies, cross-platform)
# Compatible with Python zipfile, macOS Archive Utility / unzip, Windows Explorer, 7-Zip
# ---------------------------------------------------------------------------

def _build_crc32_table() -> list[int]:
    table: list[int] = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = ((c >> 1) ^ 0xEDB88320) if (c & 1) else (c >> 1)
        table.append(c)
    return table


_CRC32_TABLE = _build_crc32_table()


class _ZipCryptoEncrypter:
    """PKWARE traditional ZipCrypto stream cipher."""

    def __init__(self, password_bytes: bytes) -> None:
        self.key0 = 0x12345678
        self.key1 = 0x23456789
        self.key2 = 0x34567890
        for b in password_bytes:
            self._update_keys(b)

    def _crc32(self, ch: int, crc: int) -> int:
        return ((crc >> 8) & 0x00FFFFFF) ^ _CRC32_TABLE[(crc ^ ch) & 0xFF]

    def _update_keys(self, byte_val: int) -> None:
        self.key0 = self._crc32(byte_val, self.key0)
        self.key1 = (self.key1 + (self.key0 & 0xFF)) & 0xFFFFFFFF
        self.key1 = (self.key1 * 134775813 + 1) & 0xFFFFFFFF
        self.key2 = self._crc32((self.key1 >> 24) & 0xFF, self.key2)

    def _decrypt_byte(self) -> int:
        temp = (self.key2 | 2) & 0xFFFF
        return ((temp * (temp ^ 1)) >> 8) & 0xFF

    def encrypt_bytes(self, data: bytes) -> bytes:
        out = bytearray(len(data))
        for idx, b in enumerate(data):
            k = self._decrypt_byte()
            self._update_keys(b)
            out[idx] = b ^ k
        return bytes(out)


def _dos_datetime(dt: datetime) -> tuple[int, int]:
    dos_time = (dt.hour << 11) | (dt.minute << 5) | (dt.second // 2)
    year = max(1980, dt.year)
    dos_date = ((year - 1980) << 9) | (dt.month << 5) | dt.day
    return dos_time, dos_date


def _build_encrypted_zip_bytes(
    entries: list[tuple[str, bytes]],
    password: str,
) -> bytes:
    """Build a standard ZipCrypto-encrypted ZIP archive in memory."""
    pwd_bytes = password.encode("utf-8")
    dos_time, dos_date = _dos_datetime(datetime.now())
    buf = BytesIO()
    central_directory: list[bytes] = []

    for arcname, raw_data in entries:
        name_bytes = arcname.encode("utf-8")
        crc = zlib.crc32(raw_data) & 0xFFFFFFFF
        uncompressed_size = len(raw_data)

        compressor = zlib.compressobj(level=6, method=zlib.DEFLATED, wbits=-15)
        compressed_payload = compressor.compress(raw_data) + compressor.flush()

        encrypter = _ZipCryptoEncrypter(pwd_bytes)
        check_byte = (crc >> 24) & 0xFF
        salt_header = secrets.token_bytes(11) + bytes([check_byte])
        encrypted_stream = encrypter.encrypt_bytes(salt_header) + encrypter.encrypt_bytes(
            compressed_payload
        )
        compressed_size = len(encrypted_stream)

        # Bit 0: encrypted, Bit 11: UTF-8 filename encoding
        flags = 0x0001 | 0x0800
        method = zipfile.ZIP_DEFLATED
        local_offset = buf.tell()

        local_header = struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50,  # Local file header signature
            20,  # Version needed to extract (2.0)
            flags,
            method,
            dos_time,
            dos_date,
            crc,
            compressed_size,
            uncompressed_size,
            len(name_bytes),
            0,  # Extra field length
        )
        buf.write(local_header)
        buf.write(name_bytes)
        buf.write(encrypted_stream)

        central_header = struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50,  # Central directory header signature
            20,  # Version made by
            20,  # Version needed to extract
            flags,
            method,
            dos_time,
            dos_date,
            crc,
            compressed_size,
            uncompressed_size,
            len(name_bytes),
            0,  # Extra field length
            0,  # File comment length
            0,  # Disk number start
            0,  # Internal file attributes
            0,  # External file attributes
            local_offset,
        )
        central_directory.append(central_header + name_bytes)

    cd_offset = buf.tell()
    cd_data = b"".join(central_directory)
    buf.write(cd_data)
    cd_size = len(cd_data)

    eocd = struct.pack(
        "<IHHHHIIH",
        0x06054B50,  # End of central directory signature
        0,  # Number of this disk
        0,  # Disk where central directory starts
        len(entries),
        len(entries),
        cd_size,
        cd_offset,
        0,  # ZIP file comment length
    )
    buf.write(eocd)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Backup Export & Import
# ---------------------------------------------------------------------------

def _snapshot_sqlite_bytes(db_path: Path) -> bytes:
    """Safely snapshot SQLite database using the online backup() API."""
    if not db_path.is_file():
        init_db(db_path)

    with tempfile.TemporaryDirectory() as tmpdir:
        snap_path = Path(tmpdir) / "vinyl.db"
        with get_db(db_path) as src_conn:
            dst_conn = sqlite3.connect(str(snap_path))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        return snap_path.read_bytes()


def create_backup_zip(
    *,
    db_path: Optional[Path] = None,
    covers_dir: Optional[Path] = None,
    password: Optional[str] = None,
) -> tuple[bytes, str]:
    """Snapshot vinyl.db + covers/ into a .zip archive (optionally encrypted)."""
    clean_password = validate_backup_password(password)
    target_db = db_path or DB_PATH
    target_covers = covers_dir or COVERS_DIR

    entries: list[tuple[str, bytes]] = [
        ("data/vinyl.db", _snapshot_sqlite_bytes(target_db))
    ]

    if target_covers.is_dir():
        for file_path in sorted(target_covers.iterdir()):
            if not file_path.is_file():
                continue
            if file_path.name.startswith("."):
                continue
            entries.append((f"covers/{file_path.name}", file_path.read_bytes()))

    filename = f"vinyl-backup-{datetime.now().strftime('%Y%m%d-%H%M')}.zip"

    if clean_password:
        zip_bytes = _build_encrypted_zip_bytes(entries, clean_password)
    else:
        buf = BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for arcname, raw_data in entries:
                zf.writestr(arcname, raw_data)
        zip_bytes = buf.getvalue()

    return zip_bytes, filename


def _is_safe_member_path(name: str) -> bool:
    if not name or name.startswith("/") or name.startswith("\\"):
        return False
    parts = Path(name).parts
    if any(part in ("..", "") for part in parts):
        return False
    return True


def _validate_sqlite_file(candidate_db: Path) -> int:
    """Verify candidate_db is a valid SQLite DB with records & tracks tables; return record count."""
    try:
        conn = sqlite3.connect(str(candidate_db))
        try:
            integrity = conn.execute("PRAGMA integrity_check;").fetchone()
            if not integrity or str(integrity[0]).lower() != "ok":
                raise BackupError(400, "備份檔內的 vinyl.db 已損毀，無法還原。")
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "records" not in tables or "tracks" not in tables:
                raise BackupError(400, "備份檔內的 vinyl.db 缺少必要的 records 或 tracks 資料表。")
            count = int(conn.execute("SELECT COUNT(*) FROM records").fetchone()[0])
            return count
        finally:
            conn.close()
    except BackupError:
        raise
    except sqlite3.DatabaseError as exc:
        raise BackupError(400, f"備份檔內的 vinyl.db 不是合法的 SQLite 資料庫：{exc}") from exc


def restore_backup_zip(
    zip_bytes: bytes,
    *,
    password: Optional[str] = None,
    db_path: Optional[Path] = None,
    covers_dir: Optional[Path] = None,
) -> dict[str, int | str]:
    """Validate and restore vinyl.db and covers/ from an uploaded .zip backup."""
    if not zip_bytes:
        raise BackupError(400, "上傳的備份檔案為空。")
    if len(zip_bytes) > MAX_BACKUP_BYTES:
        raise BackupError(400, "備份檔案過大（上限 200 MB）。")

    target_db = db_path or DB_PATH
    target_covers = covers_dir or COVERS_DIR
    pwd_bytes = password.strip().encode("utf-8") if (password and password.strip()) else None

    try:
        zf = zipfile.ZipFile(BytesIO(zip_bytes), mode="r")
    except zipfile.BadZipFile as exc:
        raise BackupError(400, "上傳的檔案不是有效的 .zip 備份檔。") from exc

    with zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if not infos:
            raise BackupError(400, "備份 .zip 檔案內沒有任何資料。")

        for info in infos:
            if not _is_safe_member_path(info.filename):
                raise BackupError(400, f"備份檔包含不安全的路徑：{info.filename}")

        is_encrypted = any((info.flag_bits & 0x1) != 0 for info in infos)
        if is_encrypted and not pwd_bytes:
            raise BackupError(
                401,
                "此備份檔已加密，請輸入備份密碼後再進行還原。",
                password_required=True,
            )

        # Locate vinyl.db inside archive (accept both data/vinyl.db and vinyl.db)
        db_info: Optional[zipfile.ZipInfo] = None
        cover_infos: list[zipfile.ZipInfo] = []
        for info in infos:
            normalized = info.filename.replace("\\", "/").lstrip("./")
            if normalized in ("data/vinyl.db", "vinyl.db"):
                db_info = info
            elif normalized.startswith("covers/"):
                rel_name = normalized.removeprefix("covers/")
                if rel_name and "/" not in rel_name and not rel_name.startswith("."):
                    if Path(rel_name).suffix.lower() in ALLOWED_COVER_EXTS:
                        cover_infos.append(info)

        if db_info is None:
            raise BackupError(400, "備份檔內找不到 vinyl.db，請確認是否為本系統匯出的備份檔。")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            extracted_db = tmp_path / "vinyl.db"
            extracted_covers = tmp_path / "covers"
            extracted_covers.mkdir(parents=True, exist_ok=True)

            try:
                extracted_db.write_bytes(zf.read(db_info, pwd=pwd_bytes))
                for c_info in cover_infos:
                    fname = Path(c_info.filename.replace("\\", "/")).name
                    (extracted_covers / fname).write_bytes(zf.read(c_info, pwd=pwd_bytes))
            except RuntimeError as exc:
                msg = str(exc).lower()
                if "password" in msg or "encrypted" in msg:
                    raise BackupError(400, "備份密碼錯誤，請重新確認密碼後再試。") from exc
                raise BackupError(400, f"解壓縮備份檔失敗：{exc}") from exc
            except (zipfile.BadZipFile, zlib.error) as exc:
                if is_encrypted:
                    raise BackupError(400, "備份密碼錯誤或備份檔已損毀，請重新確認密碼。") from exc
                raise BackupError(400, "備份檔已損毀，無法解壓縮。") from exc

            # Validate SQLite DB integrity & schema before touching live files
            records_count = _validate_sqlite_file(extracted_db)

            # Safe live DB replacement using SQLite online backup() API
            target_db.parent.mkdir(parents=True, exist_ok=True)
            src_conn = sqlite3.connect(str(extracted_db))
            try:
                dst_conn = sqlite3.connect(str(target_db))
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
            finally:
                src_conn.close()

            # Ensure any older backup schema is upgraded cleanly
            init_db(target_db)

            # Replace covers/ contents (preserve hidden files such as .gitkeep)
            target_covers.mkdir(parents=True, exist_ok=True)
            for existing in target_covers.iterdir():
                if existing.is_file() and not existing.name.startswith("."):
                    existing.unlink()

            covers_restored = 0
            for cover_file in sorted(extracted_covers.iterdir()):
                if cover_file.is_file():
                    shutil.copy2(cover_file, target_covers / cover_file.name)
                    covers_restored += 1

    return {
        "message": f"備份還原成功（已還原 {records_count} 筆黑膠與 {covers_restored} 張封面圖）",
        "records_count": records_count,
        "covers_count": covers_restored,
    }
