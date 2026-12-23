"""Desktop application launcher for Crate (pywebview window + local/NAS mode + browser fallback)."""

from __future__ import annotations

import argparse
import base64
import json
import multiprocessing
from pathlib import Path
import socket
import sys
import threading
import time
from typing import Any, Optional
from urllib.parse import urlparse
import webbrowser

import httpx
import uvicorn

from app.database import init_db
from app.main import app as fastapi_app, register_desktop_focus_callback
from app.paths import DATA_DIR, ensure_runtime_dirs

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PREFERRED_PORT = 8000
WINDOW_TITLE = "Crate"
WINDOW_WIDTH = 1280
WINDOW_HEIGHT = 840
WINDOW_MIN_SIZE = (860, 620)
DESKTOP_CONFIG_PATH = DATA_DIR / "desktop_config.json"


def normalize_remote_url(raw_url: str) -> str:
    """Normalize and validate a user-entered NAS/remote server URL."""
    text = str(raw_url or "").strip()
    if not text:
        raise ValueError("請輸入 NAS 伺服器網址（例如 http://192.168.1.100:8000 或 http://100.x.y.z:8000）")
    if "://" not in text:
        text = f"http://{text}"
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("伺服器網址格式無效，請使用 http:// 或 https:// 開頭的完整位址")
    clean_path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{clean_path}"


def build_window_title(active_mode: str, remote_url: str = "") -> str:
    """Build a clear window title indicating whether Local or NAS mode is active."""
    if active_mode == "remote" and remote_url:
        host = urlparse(remote_url).netloc or remote_url
        return f"{WINDOW_TITLE} [NAS: {host}]"
    return f"{WINDOW_TITLE}（本機模式）"


def _with_cache_bust(url: str) -> str:
    """Append a lightweight timestamp query parameter so WebView always fetches fresh HTML."""
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}_v={int(time.time())}"


def load_desktop_config(config_path: Optional[Path] = None) -> dict[str, str]:
    """Load persisted desktop connection preference (defaults to standalone local mode)."""
    path = config_path or DESKTOP_CONFIG_PATH
    default_cfg = {"connection_mode": "local", "remote_url": ""}
    if not path.is_file():
        return default_cfg
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default_cfg
        mode = str(raw.get("connection_mode") or "local").strip().lower()
        if mode not in ("local", "remote"):
            mode = "local"
        remote_url = str(raw.get("remote_url") or "").strip()
        if remote_url:
            try:
                remote_url = normalize_remote_url(remote_url)
            except ValueError:
                remote_url = ""
        if mode == "remote" and not remote_url:
            mode = "local"
        return {"connection_mode": mode, "remote_url": remote_url}
    except (OSError, ValueError):
        return default_cfg


def save_desktop_config(
    mode: str,
    remote_url: str = "",
    config_path: Optional[Path] = None,
) -> dict[str, str]:
    """Persist desktop connection mode to local config file."""
    clean_mode = "remote" if str(mode).strip().lower() == "remote" else "local"
    clean_url = str(remote_url or "").strip()
    if clean_url:
        clean_url = normalize_remote_url(clean_url)
    if clean_mode == "remote" and not clean_url:
        raise ValueError("切換至 NAS 模式前，請先填寫 NAS 伺服器網址")

    payload = {"connection_mode": clean_mode, "remote_url": clean_url}
    path = config_path or DESKTOP_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def check_remote_server(raw_url: str, timeout_seconds: float = 3.5) -> dict[str, Any]:
    """Verify that a remote Vinyl Archive NAS server is reachable."""
    try:
        normalized = normalize_remote_url(raw_url)
    except ValueError as exc:
        return {"ok": False, "normalized_url": "", "error": str(exc)}

    # Prefer /api/health (always public even when APP_ACCESS_PASSWORD is set);
    # fall back to /api/auth/status or /api/settings for older NAS containers.
    probe_paths = ("/api/health", "/api/auth/status", "/api/settings")
    last_error = "無法連線至遠端伺服器"
    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
            for suffix in probe_paths:
                try:
                    res = client.get(f"{normalized}{suffix}")
                    if res.status_code in (200, 401):
                        return {"ok": True, "normalized_url": normalized}
                    last_error = f"伺服器回應異常（HTTP {res.status_code}）"
                except httpx.HTTPError as exc:
                    last_error = f"無法連線至 {normalized}（{exc.__class__.__name__}）"
                    break
    except Exception as exc:
        last_error = f"連線測試失敗：{exc}"

    return {"ok": False, "normalized_url": normalized, "error": last_error}


def find_available_port(
    preferred: int = DEFAULT_PREFERRED_PORT,
    host: str = DEFAULT_HOST,
) -> int:
    """Try binding the preferred loopback port first; fall back to an OS-assigned free port."""
    if preferred and preferred > 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, preferred))
                return preferred
            except OSError:
                pass

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def wait_for_server_ready(base_url: str, timeout_seconds: float = 12.0) -> bool:
    """Poll the local FastAPI server until it responds cleanly."""
    deadline = time.monotonic() + timeout_seconds
    health_url = f"{base_url}/api/health"
    with httpx.Client(timeout=1.5) as client:
        while time.monotonic() < deadline:
            try:
                res = client.get(health_url)
                if res.status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(0.12)
    return False


class EmbeddedServer:
    """Background Uvicorn server running FastAPI in a daemon thread."""

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self._config = uvicorn.Config(
            fastapi_app,
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
            log_config=None,
        )
        self._server = uvicorn.Server(self._config)
        # Prevent Uvicorn from trying to install signal handlers in a non-main thread
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._thread = threading.Thread(
            target=self._server.run,
            name="vinyl-archive-uvicorn",
            daemon=True,
        )

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def is_running(self) -> bool:
        return self._thread.is_alive() and not self._server.should_exit

    def start(self) -> bool:
        self._thread.start()
        return wait_for_server_ready(self.base_url)

    def stop(self, timeout_seconds: float = 4.0) -> None:
        self._server.should_exit = True
        if self._thread.is_alive():
            self._thread.join(timeout=timeout_seconds)


class LocalServerController:
    """Lazy start/stop controller for the embedded local FastAPI server."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_HOST,
        preferred_port: int = DEFAULT_PREFERRED_PORT,
        initial_server: Optional[EmbeddedServer] = None,
    ) -> None:
        self._host = host
        self._preferred_port = preferred_port
        self._server: Optional[EmbeddedServer] = initial_server
        self._lock = threading.Lock()

    @property
    def server(self) -> Optional[EmbeddedServer]:
        return self._server

    def ensure_started(self) -> str:
        with self._lock:
            if self._server is not None and getattr(self._server, "is_running", True):
                return self._server.base_url
            ensure_runtime_dirs()
            init_db()
            port = find_available_port(preferred=self._preferred_port, host=self._host)
            srv = EmbeddedServer(host=self._host, port=port)
            if not srv.start():
                srv.stop()
                raise RuntimeError("本機後端伺服器啟動逾時")
            self._server = srv
            return srv.base_url

    def stop(self) -> None:
        with self._lock:
            if self._server is not None:
                self._server.stop()
                self._server = None


class DesktopBridge:
    """JS-callable bridge exposed as `window.pywebview.api` inside the desktop window."""

    def __init__(
        self,
        *,
        server_controller: Optional[LocalServerController] = None,
        config_path: Optional[Path] = None,
        active_mode: str = "local",
        active_remote_url: str = "",
        fallback_reason: str = "",
    ) -> None:
        self._window: Any = None
        self._server_controller = server_controller
        self._config_path = config_path
        self._active_mode = active_mode
        self._active_remote_url = active_remote_url
        self._fallback_reason = fallback_reason

    def attach_window(self, window: Any) -> None:
        self._window = window

    def get_connection_config(self) -> dict[str, Any]:
        """Return current desktop connection mode, configured NAS URL, and any startup fallback notice."""
        cfg = load_desktop_config(self._config_path)
        fallback = self._fallback_reason
        # Consume one-time fallback notice so it only toasts once after startup
        self._fallback_reason = ""
        return {
            "is_desktop": True,
            "configured_mode": cfg["connection_mode"],
            "active_mode": self._active_mode,
            "remote_url": cfg["remote_url"] or self._active_remote_url,
            "active_remote_url": self._active_remote_url if self._active_mode == "remote" else "",
            "fallback_reason": fallback,
        }

    def test_remote_connection(self, url: str) -> dict[str, Any]:
        """Test reachability of a remote NAS server from Python (avoids browser CORS limits)."""
        return check_remote_server(url)

    def set_connection_mode(self, mode: str, remote_url: str = "") -> dict[str, Any]:
        """Switch the standalone desktop window between Local mode and Remote NAS mode."""
        clean_mode = "remote" if str(mode or "").strip().lower() == "remote" else "local"

        if clean_mode == "remote":
            probe = check_remote_server(remote_url)
            if not probe["ok"]:
                return {"ok": False, "error": probe.get("error") or "無法連線至遠端 NAS"}
            target_url = probe["normalized_url"]
            try:
                save_desktop_config("remote", target_url, self._config_path)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

            self._active_mode = "remote"
            self._active_remote_url = target_url
            new_title = build_window_title("remote", target_url)

            def _navigate_remote() -> None:
                time.sleep(0.18)
                if self._window is not None:
                    try:
                        self._window.set_title(new_title)
                    except Exception:
                        pass
                    try:
                        self._window.load_url(_with_cache_bust(target_url))
                    except Exception:
                        pass
                if self._server_controller is not None:
                    time.sleep(0.4)
                    self._server_controller.stop()

            threading.Thread(target=_navigate_remote, daemon=True).start()
            return {"ok": True, "active_mode": "remote", "url": target_url}

        # Switching to Local standalone mode
        if self._server_controller is None:
            return {"ok": False, "error": "本機伺服器控制器未初始化"}
        try:
            local_url = self._server_controller.ensure_started()
        except Exception as exc:
            return {"ok": False, "error": f"無法啟動本機資料庫伺服器：{exc}"}

        cfg = load_desktop_config(self._config_path)
        keep_remote = str(remote_url or "").strip() or cfg.get("remote_url", "")
        try:
            save_desktop_config("local", keep_remote, self._config_path)
        except ValueError:
            save_desktop_config("local", "", self._config_path)

        self._active_mode = "local"
        self._active_remote_url = ""
        new_title = build_window_title("local")

        def _navigate_local() -> None:
            time.sleep(0.18)
            if self._window is not None:
                try:
                    self._window.set_title(new_title)
                except Exception:
                    pass
                try:
                    self._window.load_url(_with_cache_bust(local_url))
                except Exception:
                    pass

        threading.Thread(target=_navigate_local, daemon=True).start()
        return {"ok": True, "active_mode": "local", "url": local_url}

    def open_external_url(self, url: str) -> dict[str, Any]:
        """Open OAuth / external links in the user's default system browser."""
        clean = str(url or "").strip()
        if not clean.startswith(("http://", "https://")):
            return {"ok": False, "error": "Unsupported URL scheme"}
        opened = webbrowser.open(clean, new=2)
        return {"ok": bool(opened)}

    def save_backup_file(self, filename: str, base64_data: str) -> dict[str, Any]:
        """Show a native Save File dialog and write the exported .zip backup bytes."""
        safe_name = Path(str(filename or "vinyl-backup.zip")).name
        if not safe_name.lower().endswith(".zip"):
            safe_name = f"{safe_name}.zip"

        try:
            raw_bytes = base64.b64decode(base64_data)
        except Exception as exc:
            return {"saved": False, "error": f"備份資料編碼錯誤：{exc}"}

        if self._window is None:
            return {"saved": False, "error": "Desktop window is not attached"}

        try:
            import webview  # type: ignore[import-not-found]

            dialog_type = getattr(getattr(webview, "FileDialog", None), "SAVE", None)
            if dialog_type is None:
                dialog_type = getattr(webview, "SAVE_DIALOG", 20)

            selected = self._window.create_file_dialog(
                dialog_type,
                directory=str(Path.home() / "Downloads"),
                save_filename=safe_name,
                file_types=("ZIP Archive (*.zip)",),
            )
        except Exception as exc:
            return {"saved": False, "error": f"無法開啟儲存對話框：{exc}"}

        if not selected:
            return {"saved": False, "cancelled": True}

        target_str = selected[0] if isinstance(selected, (list, tuple)) else str(selected)
        target_path = Path(target_str)
        if target_path.suffix.lower() != ".zip":
            target_path = target_path.with_suffix(".zip")

        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_bytes(raw_bytes)
        except OSError as exc:
            return {"saved": False, "error": f"寫入檔案失敗：{exc}"}

        return {"saved": True, "path": str(target_path), "filename": target_path.name}


def launch_browser_fallback(base_url: str, server: Optional[EmbeddedServer]) -> int:
    """Fallback mode: open system default browser and keep server alive until Ctrl+C."""
    print(f"[Crate] 已啟動：{base_url}", flush=True)
    webbrowser.open(base_url, new=2)
    if server is None:
        return 0
    print("[Crate] 正在使用系統預設瀏覽器開啟（按 Ctrl+C 結束程式）...", flush=True)
    try:
        while server._thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


def focus_desktop_window(window: Any) -> bool:
    """Bring the standalone pywebview desktop window back to the foreground."""
    if sys.platform == "darwin":
        try:
            from AppKit import NSApplication  # type: ignore[import-not-found]
            from PyObjCTools import AppHelper  # type: ignore[import-not-found]

            def _activate_mac() -> None:
                try:
                    if hasattr(window, "restore"):
                        window.restore()
                except Exception:
                    pass
                app = NSApplication.sharedApplication()
                app.activateIgnoringOtherApps_(True)
                for ns_win in app.windows() or []:
                    try:
                        ns_win.makeKeyAndOrderFront_(None)
                    except Exception:
                        pass

            AppHelper.callAfter(_activate_mac)
            return True
        except Exception:
            pass

    focused = False
    try:
        if hasattr(window, "restore"):
            window.restore()
            focused = True
        if hasattr(window, "on_top"):
            window.on_top = True
            window.on_top = False
            focused = True
    except Exception:
        pass
    return focused


def launch_desktop_window(
    base_url: str,
    server: Optional[EmbeddedServer],
    *,
    server_controller: Optional[LocalServerController] = None,
    active_mode: str = "local",
    active_remote_url: str = "",
    fallback_reason: str = "",
) -> int:
    """Launch standalone pywebview desktop window; fall back to browser on any WebView error."""
    controller = server_controller or LocalServerController(initial_server=server)
    try:
        import webview  # type: ignore[import-not-found]
    except Exception as exc:
        print(f"[Crate] 未偵測到 pywebview（{exc}），自動切換為系統預設瀏覽器模式。", flush=True)
        return launch_browser_fallback(base_url, server)

    bridge = DesktopBridge(
        server_controller=controller,
        active_mode=active_mode,
        active_remote_url=active_remote_url,
        fallback_reason=fallback_reason,
    )
    window_title = build_window_title(active_mode, active_remote_url)
    try:
        window = webview.create_window(
            title=window_title,
            url=_with_cache_bust(base_url),
            js_api=bridge,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            min_size=WINDOW_MIN_SIZE,
            text_select=True,
        )
        bridge.attach_window(window)
        register_desktop_focus_callback(lambda: focus_desktop_window(window))
        try:
            webview.start(debug=False, private_mode=False)
        except TypeError:
            webview.start(debug=False)
    except Exception as exc:
        register_desktop_focus_callback(None)
        print(f"[Crate] 獨立視窗初始化失敗（{exc}），自動降級改以系統預設瀏覽器開啟。", flush=True)
        return launch_browser_fallback(base_url, server)
    finally:
        register_desktop_focus_callback(None)
        if server_controller is not None:
            server_controller.stop()
        elif server is not None:
            server.stop()

    return 0


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Launch Crate desktop application.")
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PREFERRED_PORT,
        help="Preferred local loopback port (default: 8000; auto-picks a free port if busy).",
    )
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Force opening in the system default web browser instead of a standalone window.",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Force launching in local standalone database mode.",
    )
    parser.add_argument(
        "--remote",
        type=str,
        default="",
        help="Connect directly to a remote Crate NAS URL for this launch.",
    )
    return parser.parse_args(argv)


def _configure_frozen_stdio() -> None:
    """Guard stdout/stderr in windowed PyInstaller builds (where stdio streams may be None)."""
    if not getattr(sys, "frozen", False):
        return
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        log_file = open(DATA_DIR / "desktop.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_file
        if sys.stderr is None:
            sys.stderr = log_file
    except OSError:
        pass


def main(argv: Optional[list[str]] = None) -> int:
    multiprocessing.freeze_support()
    ensure_runtime_dirs()
    _configure_frozen_stdio()
    args = parse_args(argv)

    cfg = load_desktop_config()
    requested_mode = cfg["connection_mode"]
    requested_remote = cfg["remote_url"]

    if args.local:
        requested_mode = "local"
    elif args.remote and args.remote.strip():
        requested_mode = "remote"
        requested_remote = args.remote.strip()

    controller = LocalServerController(host=DEFAULT_HOST, preferred_port=args.port)
    active_mode = "local"
    active_remote_url = ""
    fallback_reason = ""
    target_url = ""

    if requested_mode == "remote" and requested_remote:
        probe = check_remote_server(requested_remote)
        if probe["ok"]:
            active_mode = "remote"
            active_remote_url = probe["normalized_url"]
            target_url = active_remote_url
        else:
            fallback_reason = probe.get("error") or f"無法連線至 NAS（{requested_remote}）"
            print(
                f"[Crate] {fallback_reason}，自動切換回本機模式。",
                file=sys.stderr,
            )

    if active_mode == "local":
        try:
            target_url = controller.ensure_started()
        except RuntimeError:
            print("[Crate] 後端伺服器啟動逾時，請確認系統防火牆或連接埠設定。", file=sys.stderr)
            controller.stop()
            return 1

    if args.browser:
        return launch_browser_fallback(target_url, controller.server)
    return launch_desktop_window(
        target_url,
        controller.server,
        server_controller=controller,
        active_mode=active_mode,
        active_remote_url=active_remote_url,
        fallback_reason=fallback_reason,
    )


if __name__ == "__main__":
    raise SystemExit(main())
