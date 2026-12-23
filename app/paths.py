"""Unified runtime path resolution for dev, PyInstaller desktop (.app/.exe), and NAS Docker modes."""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Mapping, Optional

APP_DIR_NAME = "Crate"


def get_bundle_root(
    *,
    is_frozen: Optional[bool] = None,
    meipass: Optional[str] = None,
) -> Path:
    """Return directory containing bundled read-only resources (e.g., static/)."""
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else is_frozen
    if frozen:
        mp = meipass if meipass is not None else getattr(sys, "_MEIPASS", None)
        if mp:
            return Path(mp).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_user_data_root(
    *,
    env: Optional[Mapping[str, str]] = None,
    is_frozen: Optional[bool] = None,
    platform_name: Optional[str] = None,
    home_dir: Optional[Path] = None,
) -> Path:
    """Return writable root directory for persistent user data (data/ and covers/).

    Resolution priority:
    1. Explicit `VINYL_DATA_DIR` environment variable (ideal for NAS Docker / custom storage).
    2. Frozen desktop bundle (PyInstaller `.app` / `.exe`):
       - macOS:   ~/Library/Application Support/Crate
       - Windows: %APPDATA%\\Crate
       - Linux:   $XDG_DATA_HOME/Crate (or ~/.local/share/Crate)
    3. Local development mode: project root directory.
    """
    environ = os.environ if env is None else env
    override = (environ.get("VINYL_DATA_DIR") or "").strip()
    if override:
        return Path(override).expanduser().resolve()

    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else is_frozen
    if not frozen:
        return Path(__file__).resolve().parent.parent

    plat = sys.platform if platform_name is None else platform_name
    home = Path.home() if home_dir is None else Path(home_dir)

    if plat == "darwin":
        return (home / "Library" / "Application Support" / APP_DIR_NAME).resolve()
    if plat.startswith("win"):
        appdata = (environ.get("APPDATA") or "").strip()
        if appdata:
            return (Path(appdata) / APP_DIR_NAME).resolve()
        return (home / "AppData" / "Roaming" / APP_DIR_NAME).resolve()

    xdg = (environ.get("XDG_DATA_HOME") or "").strip()
    if xdg:
        return (Path(xdg).expanduser() / APP_DIR_NAME).resolve()
    return (home / ".local" / "share" / APP_DIR_NAME).resolve()


IS_FROZEN: bool = bool(getattr(sys, "frozen", False))
BASE_DIR: Path = Path(__file__).resolve().parent.parent
RESOURCE_DIR: Path = get_bundle_root()
USER_DATA_ROOT: Path = get_user_data_root()

STATIC_DIR: Path = RESOURCE_DIR / "static"
DATA_DIR: Path = USER_DATA_ROOT / "data"
COVERS_DIR: Path = USER_DATA_ROOT / "covers"
DB_PATH: Path = DATA_DIR / "vinyl.db"
ENV_PATH: Path = USER_DATA_ROOT / ".env"


def ensure_runtime_dirs() -> None:
    """Ensure writable data and cover directories exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
