#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${ROOT_DIR}"

PYTHON_BIN="${ROOT_DIR}/.venv/bin/python"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="python3"
fi

echo "==> 1/3 Cleaning previous build artifacts..."
rm -rf "${ROOT_DIR}/build" "${ROOT_DIR}/dist/Crate" "${ROOT_DIR}/dist/Crate.app" "${ROOT_DIR}/dist/Crate-macOS.dmg"
export PYINSTALLER_CONFIG_DIR="${ROOT_DIR}/build/.pyinstaller_cache"
mkdir -p "${PYINSTALLER_CONFIG_DIR}"

echo "==> 2/3 Building Crate.app with PyInstaller..."
"${PYTHON_BIN}" -m PyInstaller --noconfirm --clean "${SCRIPT_DIR}/crate.spec"

APP_PATH="${ROOT_DIR}/dist/Crate.app"
if [[ ! -d "${APP_PATH}" ]]; then
  echo "ERROR: ${APP_PATH} was not created." >&2
  exit 1
fi

echo "==> 3/3 Creating drag-to-Applications installer DMG..."
DMG_STAGING="${ROOT_DIR}/build/dmg_staging"
rm -rf "${DMG_STAGING}"
mkdir -p "${DMG_STAGING}"
cp -R "${APP_PATH}" "${DMG_STAGING}/Crate.app"
ln -s /Applications "${DMG_STAGING}/Applications"

hdiutil create \
  -volname "Crate" \
  -srcfolder "${DMG_STAGING}" \
  -ov \
  -format UDZO \
  "${ROOT_DIR}/dist/Crate-macOS.dmg"

rm -rf "${DMG_STAGING}"

echo ""
echo "Build complete!"
echo "  App bundle : ${APP_PATH}"
echo "  Installer  : ${ROOT_DIR}/dist/Crate-macOS.dmg"
