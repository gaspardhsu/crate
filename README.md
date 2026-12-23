<p align="center">
  <img src="static/icons/icon-512.png" alt="Crate App Icon" width="128" height="128" />
</p>

<h1 align="center">Crate</h1>

<p align="center">個人黑膠唱片收藏管理系統 · Personal Vinyl Record Collection Manager</p>

---

## 簡介

**Crate** 是一款本機優先（Local-first）的個人黑膠唱片資料庫，以 SQLite 儲存收藏資料，並同時支援 **macOS / Windows 獨立桌面視窗** 與 **NAS Docker ＋ iOS / Android PWA** 部署，讓你在電腦整理收藏、逛唱片行時用手機即時查閱與新增唱片。

---

## 核心特色

- **黑膠與曲目管理**：完整記錄壓片版次、層架位置、保存狀況、已售出標記、多碟曲目清單與封面縮圖上傳。
- **搜尋、讀音排序與藝人關連**：模糊搜尋、日文假名自動轉羅馬拼音混合排序，以及藝人別名與團體／成員雙向關連。
- **Discogs 整合**：透過條碼、目錄號或關鍵字一鍵帶入專輯資料，並支援控速批次同步關連詞。
- **多幣別收藏金額統計**：支援多幣別記帳、參考匯率更新與金額換算排序，快速篩選未填金額、未入庫與已售出唱片。
- **多主題視覺與操作體驗**：4 套色系主題 × 日間／夜間／AUTO、專輯封面柔化背景、卡片／列表檢視、批量圈選刪除、繁中／英文雙語切換。
- **加密備份與雲端還原**：本機加密 `.zip` 備份還原，並支援綁定個人 Google Drive 雲端備份。
- **桌面單機 ＋ NAS 同步**：支援本機獨立運作，亦可直連自架 NAS 與手機 PWA 即時同步，並提供選配存取密碼鎖。

---

## 使用方式

### 方式 1：下載獨立桌面版（macOS / Windows）

> 前往 **[GitHub Releases](https://github.com/gaspardhsu/crate/releases)** 下載對應系統的封裝檔（macOS `.dmg`／Windows `.zip`），免安裝 Python 環境即可直接開啟。

- **資料儲存位置**：
  - macOS：`~/Library/Application Support/Crate/`
  - Windows：`%APPDATA%\Crate\`
- 若部分環境缺少系統原生 WebView 元件，將自動降級改以系統預設瀏覽器開啟。

### 方式 2：從原始碼在本機執行（開發者／進階使用者）

需安裝 **Python 3.12+**。

```bash
# 1. 下載專案並建立虛擬環境
git clone https://github.com/gaspardhsu/crate.git
cd crate
python3 -m venv .venv
source .venv/bin/activate   # Windows 請用：.venv\Scripts\activate

# 2. 安裝相依套件
pip install -r requirements-desktop.txt

# 3. 啟動獨立桌面視窗
python desktop_main.py
```

常用啟動參數：
- `python desktop_main.py --local`：強制以本機資料庫模式啟動。
- `python desktop_main.py --browser`：改以系統預設瀏覽器開啟。
- `python desktop_main.py --port 8010`：指定本機偏好的連接埠。

純網頁伺服器模式：
```bash
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### 方式 3：自架 NAS Docker ＋ 手機 PWA（選配）

內建 `Dockerfile` 與 `docker-compose.yml`，支援 Synology Container Manager 與標準 Docker 部署。完整步驟請見 **[NAS_DEPLOY.md](NAS_DEPLOY.md)**。

---

## 外部整合設定

- **Discogs Token（選填）**：至 [Discogs Developer Settings](https://www.discogs.com/settings/developers) 取得免費 Personal Access Token，於介面「設定 → Discogs 設定」填入即可使用（僅存於本機私密檔，不進入備份）。
- **Google Drive 備份（選填）**：獨立打包版支援一鍵 Google OAuth（PKCE S256）登入；自架原始碼或 NAS HTTPS 環境可於「設定 → 備份 / 還原 → 進階設定」自訂 OAuth 憑證。

---

## 技術架構

- **後端**：FastAPI + Uvicorn + SQLite（WAL）+ Pillow + httpx
- **前端**：離線預編譯 Tailwind CSS（零 CDN）+ 原生 HTML / Vanilla JS + PWA
- **桌面封裝**：pywebview + PyInstaller

---

## 打包獨立執行檔

若想自行封裝 macOS `.app` / `.dmg` 或 Windows `.exe`，請參考 **[packaging/BUILD_GUIDE.md](packaging/BUILD_GUIDE.md)**。

---

## 執行測試

```bash
python -m unittest discover -s tests -v
```

---

## 授權條款

本專案採用 [MIT License](LICENSE) 釋出。
