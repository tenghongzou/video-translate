# 打包（macOS）

## 建置

```bash
# 需求：.venv 已安裝專案相依 + pyinstaller（>= 6.21，支援 Python 3.14）
scripts/build_macos.sh
```

產出 `dist/VideoTranslate.app`（onedir + windowed，Apple Silicon 上為 arm64）。
中間產物在 `build/`，重跑會自動覆蓋（`--noconfirm`）。

## 驗證

```bash
# 1) 相依自我檢查（永久診斷功能）：驗證 opencc 字典、faster-whisper、
#    ctranslate2、PySide6/qfluentwidgets、PyAV 在 bundle 內可用
dist/VideoTranslate.app/Contents/MacOS/VideoTranslate --self-check

# 2) GUI 啟動煙霧測試（無頭環境）
QT_QPA_PLATFORM=offscreen dist/VideoTranslate.app/Contents/MacOS/VideoTranslate
# windowed app 雙擊時看不到 stdout；從終端機直接執行上述路徑可看 stderr
```

## Spec 重點（`packaging/VideoTranslate.spec`）

- 進入點 `packaging/launcher.py`（含 `--self-check`）。
- 版本號讀 `pyproject.toml`（單一來源）→ `CFBundleShortVersionString`。
- 資料檔（漏了會在執行期炸）：
  - `collect_data_files("opencc")`：s2twp 等 config JSON 與字典 txt
  - `collect_data_files("faster_whisper")`：silero VAD onnx
  - `collect_data_files("qfluentwidgets")`：1.11.x 資源已編進 `_rc/resource.py`
    （隨 PYZ 收），此呼叫目前為空但保留相容
  - `collect_dynamic_libs("ctranslate2")`：libctranslate2 dylib
  - `collect_dynamic_libs("llama_cpp")` + `collect_data_files("llama_cpp")`：
    內置翻譯引擎（embedded）的 libllama/libggml 系 dylib 與資源檔
- PySide6 瘦身：excludes 排掉 QtWebEngine/Qt3D/QtQuick/QtCharts/QtMultimedia
  等；另在 Analysis 後修剪 Qt plugin 連帶拖進的 QtVirtualKeyboard/QtQml/
  QtQuick/QtPdf framework（virtualkeyboard 輸入法 plugin 與 qpdf 圖片
  plugin，本 App 用不到）。**QtSvg/QtXml 是 qfluentwidgets 的硬相依，不可排除。**
- **ffmpeg 不打包**：執行期偵測 PATH，找不到時 App 內已有安裝引導
  （`brew install ffmpeg`）。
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
- App 大小約 239MB，大宗為 PySide6（~52MB）、onnxruntime（VAD 用，~64MB）、
  PyAV 內嵌 ffmpeg 函式庫（faster-whisper 解碼用，~43MB），已無明顯可再砍項。
- 無自訂 icon（`icon=None`），待設計資源後補上。
