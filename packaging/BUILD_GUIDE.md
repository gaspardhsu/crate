# Crate 桌面版封裝指南（macOS / Windows）

打包過程**只會包含乾淨的程式碼與離線靜態介面（`static/`）**，不會打包 `.env`、`data/vinyl.db`、`covers/` 或任何個人登入 Token。

> **內建 Google Drive 一鍵登入憑證（選填）**：
> 若希望打包出來的 `.app` / `.exe` 支援一鍵登入 Google Drive，請在打包前將 `app/_oauth_builtin.example.py` 複製為 `app/_oauth_builtin.py`（該檔已被 `.gitignore` 排除，不會進 Git）並填入你的 Google Cloud「電腦版應用程式」Client ID 與 Secret。

---

## 一、macOS 封裝（`.app` 與 `.dmg`）

```bash
# 1. 進入專案並啟用虛擬環境
source .venv/bin/activate

# 2. 安裝桌面與打包套件（首次執行即可）
pip install -r requirements-desktop.txt

# 3. 一鍵產出 dist/Crate.app 與 dist/Crate-macOS.dmg
bash packaging/build_mac.sh
```

- 產出檔案：
  - `dist/Crate.app`（可直接雙擊開啟，或拖進「應用程式」資料夾）
  - `dist/Crate-macOS.dmg`（可直接上傳至 GitHub Releases）
- 首次在其他 Mac 開啟未簽章 App 時，若遇到 Gatekeeper 提示，可在 Finder 對 `Crate.app` 按右鍵選「打開」，或至「系統設定 → 隱私權與安全性」點選「強制打開」。

---

## 二、Windows 封裝（`.exe` 與 `.zip`）

在 Windows 10 / 11（建議安裝 Python 3.12）上操作：

```bat
:: 1. 下載原始碼並建立虛擬環境
git clone https://github.com/gaspardhsu/crate.git
cd crate
py -3.12 -m venv .venv
.venv\Scripts\activate

:: 2. 安裝桌面與打包套件
pip install -r requirements-desktop.txt

:: 3. （選填）放入 app\_oauth_builtin.py 以內建 Google 電腦版憑證

:: 4. 一鍵打包
packaging\build_windows.bat
```

- 產出檔案：
  - `dist\Crate\Crate.exe`（雙擊直接啟動獨立視窗）
  - `dist\Crate-Windows.zip`（可直接上傳至 GitHub Releases，解壓縮即可執行）

---

## 三、發布至 GitHub Releases

1. 前往 `https://github.com/gaspardhsu/crate/releases` → 點 **Draft a new release**。
2. 建立版本標籤（例如 `v1.0.0`）並填寫更新說明。
3. 將 `dist/Crate-macOS.dmg` 與 `dist/Crate-Windows.zip` 拖曳上傳至附件區 → 點 **Publish release**。
