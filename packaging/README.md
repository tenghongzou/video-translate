# 打包

## 建置（macOS）

```bash
# 需求：.venv 已安裝專案相依 + pyinstaller（>= 6.21，支援 Python 3.14）
scripts/build_macos.sh
```

產出 `dist/VideoTranslate.app`（onedir + windowed，Apple Silicon 上為 arm64）。
中間產物在 `build/`，重跑會自動覆蓋（`--noconfirm`）。

## 建置（Windows）

```powershell
# 需求：.venv 已安裝專案相依 + pyinstaller（>= 6.21）
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
```

產出 `dist\VideoTranslate\VideoTranslate.exe`（onedir + windowed）。首次會自動
以 `scripts\make_icon_win.py` 產生 `packaging\VideoTranslate.ico`（與 macOS 同一套
SVG）。spec 為 `packaging\VideoTranslate.win.spec`，與 macOS 版差異：無 BUNDLE、
keyring 後端改 `keyring.backends.Windows`、圖示用 `.ico`、Qt 修剪路徑改 Windows
佈局。約 463 MB（含隨包 ffmpeg 102 MB）。

> `scripts\build_windows.ps1` 刻意保持純 ASCII——Windows PowerShell 5.1 以 ANSI
> code page（繁中為 cp950）讀 `.ps1`，非 ASCII 註解會讓解析崩潰。

## 驗證

```bash
# macOS —
# 1) 相依自我檢查（永久診斷功能）：驗證 opencc 字典、faster-whisper、
#    ctranslate2、PySide6 與 SVG 圖示 render、PyAV 在 bundle 內可用
dist/VideoTranslate.app/Contents/MacOS/VideoTranslate --self-check

# 2) GUI 啟動煙霧測試（無頭環境）
QT_QPA_PLATFORM=offscreen dist/VideoTranslate.app/Contents/MacOS/VideoTranslate
# windowed app 雙擊時看不到 stdout；從終端機直接執行上述路徑可看 stderr
```

```powershell
# Windows — windowed exe 不阻塞 shell 也不回傳 exit code 到 $LASTEXITCODE，
# 用 Start-Process -Wait -PassThru 並把輸出導向檔案才看得到：
$p = Start-Process dist\VideoTranslate\VideoTranslate.exe --self-check `
  -Wait -PassThru -RedirectStandardOutput sc.out.txt -RedirectStandardError sc.err.txt
"$($p.ExitCode)"; Get-Content sc.out.txt   # 應為 0 與各項 OK
# GUI 煙霧測試：$env:QT_QPA_PLATFORM="offscreen" 後啟動，數秒後 Stop-Process
```
（launcher.py 啟動時把 stdout/stderr reconfigure 成 UTF-8，故上述診斷在 cp950
主控台也不會 UnicodeEncodeError。）

## Spec 重點（`packaging/VideoTranslate.spec`）

- 進入點 `packaging/launcher.py`（含 `--self-check`）。
- 版本號讀 `pyproject.toml`（單一來源）→ `CFBundleShortVersionString`。
- 資料檔（漏了會在執行期炸）：
  - `collect_data_files("opencc")`：s2twp 等 config JSON 與字典 txt
  - `collect_data_files("faster_whisper")`：silero VAD onnx
  - `collect_dynamic_libs("ctranslate2")`：libctranslate2 dylib
  - `collect_dynamic_libs("llama_cpp")` + `collect_data_files("llama_cpp")`：
    內置翻譯引擎（embedded）的 libllama/libggml 系 dylib 與資源檔
- PySide6 瘦身：excludes 排掉 QtWebEngine/Qt3D/QtQuick/QtCharts/QtMultimedia
  等；另在 Analysis 後修剪 Qt plugin 連帶拖進的 QtVirtualKeyboard/QtQml/
  QtQuick/QtPdf framework（virtualkeyboard 輸入法 plugin 與 qpdf 圖片
  plugin，本 App 用不到）。**QtSvg 與 imageformats/libqsvg plugin 不可排除**——App 圖示以 SVG
  render（`video_translate.app.icons`），排掉會全部變空白。
- **ffmpeg 隨包**（研究依據：`docs/ffmpeg-bundling-research.md`）：
  `scripts/fetch_ffmpeg.py` 下載釘選版本（URL＋SHA256 寫死；macOS 用
  martin-riedl.de arm64、Windows 用 gyan.dev essentials，皆 GPL、含 libass），
  解到 `packaging/vendor/`（gitignored），spec 以 `binaries` 收入——放
  binaries 而非 datas，macOS 簽章時才會被 PyInstaller 自動重簽。執行期
  `core/audio.py` 凍結時以 `sys._MEIPASS` 定位隨包版、優先於 PATH。
  ffprobe 不隨包：片長改用 PyAV 取得。`packaging/licenses/`（GPL 全文＋
  第三方聲明）一併收進產物 `licenses/`，履行 GPL 散布義務。
- whisper 模型與 embedded 引擎的 GGUF 模型皆不打包：首次執行下載至
  platformdirs 資料目錄。

## 已知限制

- **未簽章、未公證**：首次開啟會被 Gatekeeper 攔下，需在 Finder 對
  `VideoTranslate.app` 右鍵 →「打開」（或 `xattr -dr com.apple.quarantine`）。
  正式發布需 Developer ID 簽章 + notarytool 公證。
- 產物架構跟隨建置機器（Apple Silicon → arm64），不支援交叉編譯；
  Intel mac 需在 Intel 機器（或 CI）上另行建置。
- **Windows / Linux 尚未涵蓋**：PyInstaller 無法跨平台建置，待 GitHub Actions
  matrix（PLAN 10.4）：Windows onedir exe、Linux AppImage。
- App 大小約 305MB，大宗為 PySide6（~52MB）、onnxruntime（VAD 用，~64MB）、
  隨包 ffmpeg（燒錄用，~66MB）、PyAV 內嵌 ffmpeg 函式庫（faster-whisper
  解碼用，~43MB），已無明顯可再砍項。
- 無自訂 icon（`icon=None`），待設計資源後補上。
