# Synology DS718+（DSM 7.3.2）NAS 部署與 iPhone（iOS）使用指南

本指南專為 Synology **Container Manager**（Docker）設計，完全不影響原本的 Mac／Windows 單機版。

---

## 一、NAS 端前置準備

1. 開啟 DSM「**套件中心**」，確認已安裝 **Container Manager**。
2. 開啟 DSM「**File Station**」，在 `docker` 共用資料夾下建立專案目錄：
   - `/docker/vinyl-archive`
   - `/docker/vinyl-archive/storage`（存放資料庫與封面圖，更新容器也不會遺失）
3. 將 Mac 上 `Vinyl-db` 專案內的**以下檔案與資料夾**上傳到 `/docker/vinyl-archive`：
   - `Dockerfile`
   - `.dockerignore`
   - `docker-compose.yml`
   - `.env.nas.example`
   - `requirements.txt`
   - `app/`（整個資料夾）
   - `static/`（整個資料夾）
   > 不需要上傳 `.venv/`、`data/`、`covers/`、`tests/` 或你的 `.env`。
4. 在 `/docker/vinyl-archive` 中，將 `.env.nas.example` 複製改名為 `.env`，填入你的設定：
   ```dotenv
   APP_PORT=8000
   APP_ACCESS_PASSWORD=你自訂的登入密碼
   ```
   > 若希望暫時關閉登入鎖，只要把 `APP_ACCESS_PASSWORD=` 留空再重啟專案即可。

---

## 二、在 Container Manager 啟動服務

1. 開啟 DSM **Container Manager** → 左側選「**專案（Project）**」→ 點「**新增**」。
2. 設定專案：
   - **專案名稱**：`vinyl-archive`
   - **路徑**：選擇 `/docker/vinyl-archive`
   - 系統會自動偵測到 `docker-compose.yml`，選擇「使用現有的 docker-compose.yml」。
3. 點「下一步」一路完成並建置啟動（首次建置約 1～2 分鐘，需從網路下載 `python:3.12-slim` 與套件）。
4. 啟動完成後，用同一個區網的電腦或手機瀏覽器開啟：
   `http://<你的DS718+區網IP>:8000`
   - 看到「Vinyl Archive 存取鎖定」畫面並能輸入密碼解鎖，即表示部署成功！

> **日後更新程式超簡單**：因為 `docker-compose.yml` 已唯讀掛載 `app/` 與 `static/`，之後只要把新版的 `app/` 或 `static/` 覆蓋進 `/docker/vinyl-archive/`，在 Container Manager 點「**重新啟動（Restart）**」約 3 秒即生效，不需刪除映像檔或重新建置（只有修改 `requirements.txt` 時才需要點「建置」）。

---

## 三、將現有 300 張黑膠快速移轉到 NAS

1. 在原本 Mac 的單機版點「**設定 → 備份 / 還原**」匯出一份 `.zip` 備份檔（本機或 Google Drive 皆可）。
2. 用瀏覽器開啟 NAS 上的 Vinyl Archive，進到「**設定 → 備份 / 還原**」選擇剛才的 `.zip` 還原。
3. （選配）若要在 NAS 上使用 Discogs 搜尋，到「**設定 → Discogs 設定**」貼上你的個人 Discogs Token 即可。

---

## 四、手機外網連線（Tailscale）與 iOS 加入主畫面

### 1. 設定 Tailscale（個人免費版支援 3 人／100 裝置，免開路由器 Port）
1. 在 DSM「**套件中心**」安裝官方 **Tailscale** 套件並登入授權。
2. 記下 DS718+ 取得的 Tailscale IP（例如 `100.x.y.z`）。
3. 在 iPhone 的 App Store 安裝 **Tailscale**，登入同一個帳號並打開連線開關。

### 2. iPhone（iOS）建立桌面 App 圖示（PWA）
1. 打開 iPhone **Safari**（請務必用 Safari），輸入：
   - 家中區網：`http://<DS718+區網IP>:8000`
   - 在外使用 Tailscale：`http://<DS718+的Tailscale IP>:8000`
2. 輸入 `APP_ACCESS_PASSWORD` 解鎖登入（會自動記住登入狀態 30 天）。
3. 點 Safari 底部中央的「**分享**」按鈕 → 往下滑選「**加入主畫面**」→ 點「新增」。
4. 之後直接點主畫面的黑膠圖示，就能全螢幕操作、搜尋唱片，也能直接用手機相機拍照上傳黑膠封面！

> **補充（若未來要分享給多位親友、改用 Synology DDNS＋HTTPS）**：
> 在 DSM「控制台 → 登入入口網站 → 進階 → 反向代理伺服器」新增一條 HTTPS 規則指向 `http://localhost:8000`，程式已內建 `--proxy-headers` 與 `X-Forwarded-Proto` 支援，會自動切換為安全 HTTPS Cookie 與正確的 Google Drive OAuth 回呼網址。
