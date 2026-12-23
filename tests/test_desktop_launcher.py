"""Tests for Stage B: desktop launcher port selection, JS bridges, and browser fallback."""

from __future__ import annotations

import base64
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import desktop_main


class TestDesktopLauncher(unittest.TestCase):
    def test_find_available_port_falls_back_when_preferred_occupied(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            occupied_port = blocker.getsockname()[1]

            chosen = desktop_main.find_available_port(preferred=occupied_port, host="127.0.0.1")
            self.assertNotEqual(chosen, occupied_port)
            self.assertGreater(chosen, 0)

    def test_bridge_open_external_url_scheme_guard(self) -> None:
        bridge = desktop_main.DesktopBridge()
        with patch("desktop_main.webbrowser.open", return_value=True) as mock_open:
            ok_res = bridge.open_external_url("https://accounts.google.com/o/oauth2/v2/auth")
            self.assertTrue(ok_res["ok"])
            mock_open.assert_called_once()

            bad_res = bridge.open_external_url("javascript:alert(1)")
            self.assertFalse(bad_res["ok"])
            self.assertEqual(mock_open.call_count, 1)

    def test_bridge_save_backup_file_writes_zip_and_handles_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "my-vinyl-backup.zip"
            fake_window = MagicMock()
            fake_window.create_file_dialog.return_value = str(target)

            bridge = desktop_main.DesktopBridge()
            bridge.attach_window(fake_window)

            payload = b"PK\x03\x04FAKEZIPDATA"
            res = bridge.save_backup_file("vinyl-backup.zip", base64.b64encode(payload).decode("ascii"))
            self.assertTrue(res["saved"])
            self.assertEqual(res["filename"], "my-vinyl-backup.zip")
            self.assertEqual(target.read_bytes(), payload)

            # Cancelled dialog returns cancelled=True cleanly
            fake_window.create_file_dialog.return_value = None
            cancel_res = bridge.save_backup_file("vinyl-backup.zip", base64.b64encode(payload).decode("ascii"))
            self.assertFalse(cancel_res["saved"])
            self.assertTrue(cancel_res["cancelled"])

    def test_webview_failure_automatically_falls_back_to_browser(self) -> None:
        fake_server = MagicMock()
        fake_webview = MagicMock()
        fake_webview.create_window.side_effect = RuntimeError("WebView2 runtime missing")

        with patch.dict("sys.modules", {"webview": fake_webview}), patch(
            "desktop_main.launch_browser_fallback", return_value=0
        ) as mock_fallback:
            rc = desktop_main.launch_desktop_window("http://127.0.0.1:8000", fake_server)
            self.assertEqual(rc, 0)
            mock_fallback.assert_called_once_with("http://127.0.0.1:8000", fake_server)
            fake_server.stop.assert_called_once()

    def test_oauth_callback_focuses_desktop_window_without_browser_redirect(self) -> None:
        from fastapi.testclient import TestClient

        from app.main import app, register_desktop_focus_callback

        client = TestClient(app)
        focus_calls = {"count": 0}

        def fake_focus() -> bool:
            focus_calls["count"] += 1
            return True

        try:
            register_desktop_focus_callback(fake_focus)
            res = client.get("/api/gdrive/callback", params={"error": "access_denied"})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(focus_calls["count"], 1)
            self.assertNotIn('href="/"', res.text)
            self.assertIn("/api/desktop/focus", res.text)

            focus_res = client.post("/api/desktop/focus")
            self.assertEqual(focus_res.status_code, 200)
            self.assertTrue(focus_res.json()["focused"])
            self.assertEqual(focus_calls["count"], 2)
        finally:
            register_desktop_focus_callback(None)

        # In normal browser mode (no desktop callback), <a href="/"> is preserved
        browser_res = client.get("/api/gdrive/callback", params={"error": "access_denied"})
        self.assertEqual(browser_res.status_code, 200)
        self.assertIn('href="/"', browser_res.text)

    def test_desktop_local_and_nas_connection_config_and_switching(self) -> None:
        self.assertEqual(
            desktop_main.normalize_remote_url("100.64.1.5:8000/"),
            "http://100.64.1.5:8000",
        )
        self.assertEqual(
            desktop_main.normalize_remote_url("https://myvinyl.synology.me/"),
            "https://myvinyl.synology.me",
        )
        with self.assertRaises(ValueError):
            desktop_main.normalize_remote_url("   ")

        self.assertIn("本機模式", desktop_main.build_window_title("local"))
        self.assertIn("NAS: 100.64.1.5:8000", desktop_main.build_window_title("remote", "http://100.64.1.5:8000"))

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "desktop_config.json"
            self.assertEqual(
                desktop_main.load_desktop_config(cfg_path),
                {"connection_mode": "local", "remote_url": ""},
            )

            fake_window = MagicMock()
            fake_controller = MagicMock()
            fake_controller.ensure_started.return_value = "http://127.0.0.1:8000"

            bridge = desktop_main.DesktopBridge(
                server_controller=fake_controller,
                config_path=cfg_path,
                active_mode="local",
            )
            bridge.attach_window(fake_window)

            # Unreachable NAS is rejected cleanly without mutating config
            with patch(
                "desktop_main.check_remote_server",
                return_value={"ok": False, "normalized_url": "http://100.64.1.5:8000", "error": "Timeout"},
            ):
                fail_res = bridge.set_connection_mode("remote", "100.64.1.5:8000")
                self.assertFalse(fail_res["ok"])
                self.assertEqual(desktop_main.load_desktop_config(cfg_path)["connection_mode"], "local")

            # Reachable NAS persists remote config and switches mode
            with patch(
                "desktop_main.check_remote_server",
                return_value={"ok": True, "normalized_url": "http://100.64.1.5:8000"},
            ):
                ok_remote = bridge.set_connection_mode("remote", "100.64.1.5:8000")
                self.assertTrue(ok_remote["ok"])
                self.assertEqual(ok_remote["active_mode"], "remote")
                saved = desktop_main.load_desktop_config(cfg_path)
                self.assertEqual(saved["connection_mode"], "remote")
                self.assertEqual(saved["remote_url"], "http://100.64.1.5:8000")

            # Switching back to local preserves saved remote_url for easy future reconnect
            ok_local = bridge.set_connection_mode("local")
            self.assertTrue(ok_local["ok"])
            self.assertEqual(ok_local["active_mode"], "local")
            fake_controller.ensure_started.assert_called_once()
            saved_after = desktop_main.load_desktop_config(cfg_path)
            self.assertEqual(saved_after["connection_mode"], "local")
            self.assertEqual(saved_after["remote_url"], "http://100.64.1.5:8000")


if __name__ == "__main__":
    unittest.main()
