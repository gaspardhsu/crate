"""Cover image downloading, resizing (max 800px), and JPEG compression."""

from __future__ import annotations

from io import BytesIO
import ipaddress
import logging
from pathlib import Path
import socket
from typing import Optional
from urllib.parse import urlparse

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from app.database import COVERS_DIR

logger = logging.getLogger(__name__)

MAX_COVER_DIMENSION = 800
JPEG_QUALITY = 82
MAX_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MB safety limit
DOWNLOAD_TIMEOUT_SECONDS = 15.0
DEFAULT_USER_AGENT = "VinylArchiveLocalApp/1.0"


class InvalidImageError(ValueError):
    """Raised when uploaded or downloaded bytes are not a valid image."""


def _convert_to_rgb(image: Image.Image) -> Image.Image:
    """Convert any Pillow image mode safely to RGB (compositing alpha over white)."""
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def process_and_save_cover(
    image_bytes: bytes,
    record_id: int,
    covers_dir: Optional[Path] = None,
) -> str:
    """Validate, resize (longest edge <= 800px), compress to JPEG, and save cover.

    Returns the public relative path `/covers/{record_id}.jpg`.
    """
    if not image_bytes:
        raise InvalidImageError("圖片內容為空")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise InvalidImageError("圖片檔案過大（上限 15 MB）")

    try:
        with Image.open(BytesIO(image_bytes)) as img:
            rgb_img = _convert_to_rgb(img)
            width, height = rgb_img.size
            if max(width, height) > MAX_COVER_DIMENSION:
                rgb_img.thumbnail(
                    (MAX_COVER_DIMENSION, MAX_COVER_DIMENSION),
                    Image.Resampling.LANCZOS,
                )

            target_dir = covers_dir or COVERS_DIR
            target_dir.mkdir(parents=True, exist_ok=True)
            filename = f"{record_id}.jpg"
            target_path = target_dir / filename
            rgb_img.save(
                target_path,
                format="JPEG",
                quality=JPEG_QUALITY,
                optimize=True,
            )
    except InvalidImageError:
        raise
    except (UnidentifiedImageError, OSError) as exc:
        raise InvalidImageError("無法解析圖片檔案，請確認格式為 JPG、PNG 或 WebP") from exc

    return f"/covers/{record_id}.jpg"


def _is_public_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _is_safe_remote_image_url(url: str) -> bool:
    """Block non-HTTP(S) schemes and private/loopback/link-local hosts (SSRF guard)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host in {"localhost", "0.0.0.0"} or host.endswith((".localhost", ".local", ".internal")):
        return False

    # Direct IP literal check
    try:
        ipaddress.ip_address(host)
        return _is_public_ip(host)
    except ValueError:
        pass

    # DNS resolution check (if DNS is reachable, ensure no resolved IP is internal)
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        # Offline / mocked environment: let httpx handle actual connectivity
        return True

    for info in infos:
        sockaddr = info[4]
        if sockaddr and not _is_public_ip(str(sockaddr[0])):
            return False
    return True


def download_and_save_cover(
    cover_url: str,
    record_id: int,
    *,
    covers_dir: Optional[Path] = None,
    user_agent: str = DEFAULT_USER_AGENT,
) -> Optional[str]:
    """Download an image from cover_url, compress, and save to covers/{record_id}.jpg.

    Follows error-tolerant policy: logs a warning and returns None on failure
    instead of aborting record creation or update.
    """
    url = cover_url.strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        logger.warning("略過無效的封面網址（僅支援 http/https）：%s", url)
        return None
    if not _is_safe_remote_image_url(url):
        logger.warning("略過不允許的內網或本機封面網址：%s", url)
        return None

    try:
        with httpx.Client(
            timeout=DOWNLOAD_TIMEOUT_SECONDS,
            follow_redirects=True,
            headers={"User-Agent": user_agent},
        ) as client:
            response = client.get(url)
            response.raise_for_status()
            final_url = str(getattr(response, "url", "") or "")
            if final_url.startswith(("http://", "https://")) and not _is_safe_remote_image_url(final_url):
                logger.warning("略過導向內網的封面網址：%s", final_url)
                return None
            image_bytes = response.content
    except Exception as exc:
        logger.warning("封面圖下載失敗（record_id=%s, url=%s）：%s", record_id, url, exc)
        return None

    try:
        return process_and_save_cover(image_bytes, record_id, covers_dir=covers_dir)
    except InvalidImageError as exc:
        logger.warning("下載的封面圖非合法圖片（record_id=%s, url=%s）：%s", record_id, url, exc)
        return None
