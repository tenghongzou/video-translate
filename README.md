# VideoTranslate

影片自動字幕翻譯工具：把**日文／英文**語音影片轉成**台灣繁體中文**字幕（SRT／VTT），
中文影片則免翻譯直接輸出繁中字幕。內建 GUI（拖放佇列）與 CLI 兩種操作方式。

管線：`faster-whisper` 語音辨識 → 斷句 → 翻譯引擎 → OpenCC 轉台灣繁體 → 寫字幕
（可選雙語、可選燒錄進影片）。

---

## 功能

- **來源語言**：日文 / 英文 / 中文，或 `auto` 自動偵測。中文影片不翻譯，只轉台灣正體。
- **四種翻譯引擎**（見下方）：內置免安裝、本機 Ollama、Claude API、本機 Claude Code 訂閱。
- **輸出**：`.zh-TW.srt` 或 `.zh-TW.vtt`；可加 `--bilingual` 輸出雙語（譯文＋原文）。
- **燒錄**：`--burn-in` 額外輸出把字幕燒進畫面的 `.zh-TW.mp4`（需 ffmpeg 具 libass）。
- **術語表**：YAML（`原文: 譯文`）鎖定專有名詞譯法。
- **自動校驗**：翻譯後逐行檢查（殘留簡體、沒翻到的行、爆長輸出、循環輸出、
  術語違規），有問題的行自動重翻一次；重翻結果必須更好才採用。
- **平行翻譯**：Claude 系引擎批間並發（Claude API ×4、Claude CLI ×2）、
  Ollama／自訂端點批內逐行並發 ×4（伺服器端可配 `OLLAMA_NUM_PARALLEL` 對齊）。
- 支援影片格式：`.mp4 .mkv .mov .avi .webm .m4v .ts .flv`。

---

## 需求

- **Python ≥ 3.11**
- **ffmpeg**（僅「燒錄字幕」需要；**打包版 App 已隨附**，免安裝。
  從原始碼執行時需自行安裝並在 PATH 中）
  - Windows：`winget install Gyan.FFmpeg`（燒錄需含 libass 的版本）
  - macOS：`brew install ffmpeg`
- **GPU（選用）**：有 NVIDIA GPU 時 `faster-whisper` 會大幅加速；無 GPU 亦可 CPU 執行。
- 語音辨識模型（whisper `large-v3`）與內置翻譯模型皆**首次使用時自動下載**，不含在程式內。

---

## 從原始碼執行（開發）

```bash
# 建議用 Python 3.11 建虛擬環境
py -3.11 -m venv .venv            # Windows
# python3.11 -m venv .venv        # macOS/Linux

.venv\Scripts\python -m pip install -e .   # Windows
# .venv/bin/python -m pip install -e .      # macOS/Linux
```

啟動 GUI：

```bash
.venv\Scripts\python -m video_translate.app     # Windows
# .venv/bin/python -m video_translate.app        # macOS/Linux
```

跑 CLI：

```bash
.venv\Scripts\python -m video_translate <影片> [選項]
```

---

## CLI 用法

```bash
video-translate <影片> [選項]
```

| 選項 | 說明 | 預設 |
| --- | --- | --- |
| `--source {auto,ja,en,zh}` | 來源語言；`zh` 不翻譯只轉台灣繁體 | `auto` |
| `--engine {embedded,local,claude,claude-cli}` | 翻譯引擎 | `embedded` |
| `--format {srt,vtt}` | 字幕格式 | `srt` |
| `--bilingual` | 輸出雙語字幕（譯文＋原文） | 關 |
| `--burn-in` | 額外輸出燒錄字幕的 `.zh-TW.mp4` | 關 |
| `--out <路徑>` | 自訂輸出字幕路徑 | 同名 `.zh-TW.srt` |
| `--glossary <yaml>` | 術語表（`原文: 譯文`） | 無 |
| `--whisper-model <name>` | 語音辨識模型 | `large-v3` |
| `--local-model` / `--local-url` | Ollama 模型 / 端點 | 見下 |
| `--claude-model` | Claude API 模型 | `claude-opus-4-8` |
| `--claude-cli-model` | `claude -p` 模型（haiku/sonnet/opus） | `haiku` |

範例：

```bash
# 日文影片 → 繁中 SRT（內置引擎，首次會下載模型）
video-translate movie.mkv --source ja

# 英文影片 → 雙語 VTT，走本機 Claude Code 訂閱
video-translate talk.mp4 --source en --engine claude-cli --format vtt --bilingual

# 中文影片 → 直接輸出繁中字幕（免翻譯）
video-translate show.mp4 --source zh
```

---

## 翻譯引擎

| 引擎 | 說明 | 需要 |
| --- | --- | --- |
| `embedded`（預設） | `llama-cpp-python` 直接載入 GGUF（Hunyuan-MT-7B），**免安裝 Ollama** | 首次自動下載約 4.3 GB 模型 |
| `local` | 走本機 Ollama / LM Studio 的 OpenAI 相容端點 | 自備 `http://localhost:11434/v1` 與模型 |
| `claude` | Anthropic Claude API | 環境變數 `ANTHROPIC_API_KEY` |
| `claude-cli` | 本機 Claude Code（`claude -p`），用訂閱、**不需 API key** | 已安裝並登入 claude CLI |

GUI 的「設定」對話框可切換引擎並保存；設定存於各平台的使用者設定區
（Windows：`HKCU\Software\VideoTranslate`）。

---

## 打包成桌面 App

ffmpeg 已隨包（GPL build，含 libass；授權見產物內 `licenses/`，研究依據
[`docs/ffmpeg-bundling-research.md`](docs/ffmpeg-bundling-research.md)）；
模型不含（首次使用時下載）。詳見 [`packaging/README.md`](packaging/README.md)。

**Windows**（產出 `dist\VideoTranslate\VideoTranslate.exe`）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
```

**macOS**（產出 `dist/VideoTranslate.app`）：

```bash
scripts/build_macos.sh
```

打包產物內建自我檢查，驗證關鍵相依是否齊全：

```powershell
# Windows（windowed exe 需導向檔案才看得到輸出）
$p = Start-Process dist\VideoTranslate\VideoTranslate.exe --self-check `
  -Wait -PassThru -RedirectStandardOutput sc.out.txt
"$($p.ExitCode)"; Get-Content sc.out.txt      # 應為 0，各項 OK
```

```bash
# macOS
dist/VideoTranslate.app/Contents/MacOS/VideoTranslate --self-check
```

> 兩平台皆**未簽章**：Windows 首次執行 SmartScreen 可能攔阻（選「仍要執行」），
> macOS 需右鍵 →「打開」繞過 Gatekeeper。

---

## 開發

```bash
.venv\Scripts\python -m pytest        # 執行測試
```

專案規劃見 [`PLAN.md`](PLAN.md)。
