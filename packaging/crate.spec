# -*- mode: python ; coding: utf-8 -*-
"""Cross-platform PyInstaller spec for Crate (macOS .app bundle & Windows .exe)."""

from pathlib import Path
import sys

SPEC_DIR = Path(SPECPATH).resolve()
ROOT_DIR = SPEC_DIR.parent
ICONS_DIR = SPEC_DIR / "icons"

block_cipher = None

# Bundle ONLY clean offline static assets (NEVER .env, data/, or covers/)
datas = [
    (str(ROOT_DIR / "static"), "static"),
]

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "multipart",
    "python_multipart",
    "webview",
]

# Include local gitignored built-in Google Desktop OAuth credentials if present at build time
if (ROOT_DIR / "app" / "_oauth_builtin.py").is_file():
    hiddenimports.append("app._oauth_builtin")

if sys.platform == "darwin":
    hiddenimports.extend(
        [
            "webview.platforms.cocoa",
            "AppKit",
            "Foundation",
            "WebKit",
            "PyObjCTools.AppHelper",
        ]
    )
    icon_file = str(ICONS_DIR / "app_icon.icns")
elif sys.platform.startswith("win"):
    hiddenimports.extend(
        [
            "webview.platforms.edgechromium",
            "webview.platforms.winforms",
            "clr",
            "clr_loader",
            "pythonnet",
        ]
    )
    icon_file = str(ICONS_DIR / "app_icon.ico")
else:
    icon_file = str(ICONS_DIR / "app_icon.png")

a = Analysis(
    [str(ROOT_DIR / "desktop_main.py")],
    pathex=[str(ROOT_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "unittest",
        "pytest",
        "matplotlib",
        "numpy",
        "scipy",
        "pandas",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Crate",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_file,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Crate",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Crate.app",
        icon=icon_file,
        bundle_identifier="io.github.gaspardhsu.crate",
        version="1.0.0",
        info_plist={
            "CFBundleName": "Crate",
            "CFBundleDisplayName": "Crate",
            "CFBundleShortVersionString": "1.0.0",
            "CFBundleVersion": "1.0.0",
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
            # Allow loopback http://127.0.0.1 and optional LAN/Tailscale HTTP NAS connections
            "NSAppTransportSecurity": {
                "NSAllowsArbitraryLoads": True,
                "NSAllowsLocalNetworking": True,
            },
        },
    )
