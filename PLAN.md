# 影片自動字幕翻譯工具 — 規劃書

## 1. 目標

輸入一支影片（日文或英文語音），自動產出**台灣繁體中文**字幕：

- 支援 日文 → 繁體中文、英文 → 繁體中文
- **絕對不可輸出簡體中文**（含簡體字形與中國大陸用語，例如「视频/軟件/信息」→ 應為「影片/軟體/資訊」）
- 輸出標準 SRT / VTT 字幕檔，可選擇性將字幕燒錄進影片

## 2. 處理流程（Pipeline）

```
影片檔 (mp4/mkv/mov...)
   │
   ▼ ① ffmpeg 抽取音訊（16kHz mono wav）
   ▼ ② 語音辨識 ASR（faster-whisper large-v3，含時間軸）
   ▼ ③ 字幕分段整理（合併過短句、拆分過長句、限制每行字數）
   ▼ ④ 翻譯（Claude API，帶上下文整批翻譯 + 術語表）
   ▼ ⑤ 繁體中文保證層(OpenCC s2twp 轉換 + 簡體字偵測驗證)
   ▼ ⑥ 輸出 SRT / VTT（可選：原文+譯文雙語字幕）
   ▼ ⑦（可選）ffmpeg 燒錄字幕成新影片
```

## 3. 技術選型

| 環節 | 選擇 | 理由 |
|---|---|---|
| 語言 | Python 3.11+ | ASR / 字幕 / OpenCC 生態最完整 |
| 音訊抽取 | ffmpeg | 業界標準，`brew install ffmpeg` |
| ASR | **faster-whisper**（large-v3）；Apple Silicon 可改用 **mlx-whisper** 加速 | 本地執行、免費、日英辨識準確、輸出 segment 時間軸 |
| 翻譯 | **Claude API**（`claude-opus-4-8`，官方 `anthropic` SDK） | 翻譯品質遠勝傳統 MT，可用 prompt 強制台灣用語、可帶前後文與術語表 |
| 繁中保證 | **OpenCC `s2twp`** + 簡體字偵測 | 就算模型偶爾漏出簡體字也會被轉換/攔截；`s2twp` 同時處理台灣慣用詞 |
| 字幕格式 | `srt` / 自寫 VTT writer | 輕量 |
| CLI | `typer` 或 `argparse` | MVP 用 argparse 即可 |

## 4. 「不可以是簡體中文」的三層保證

1. **Prompt 層**：system prompt 明確要求「臺灣正體中文（zh-TW），使用台灣慣用詞彙，禁止任何簡體字與中國大陸用語」，並附常見錯誤對照（视频→影片、软件→軟體、信息→資訊、通过→透過…）。
2. **後處理層**：所有譯文一律過 OpenCC `s2twp`（簡→繁 + 台灣用語轉換）。對已是繁體的文字做 s2twp 是安全的（幾乎恆等）。
3. **驗證層**：輸出前用「簡繁差異字集」掃描每一句（例：`opencc t2s` round-trip 比對，或比對 `s2t(text) != text` 判斷含簡體字），發現殘留簡體字即記 log 並自動重翻該句。

## 4.5 翻譯引擎選項（本地小模型 vs Claude API）

`translator.py` 抽象成 Engine 介面，可切換：

| 引擎 | 模型 | 繁中支援 | 大小/需求 | 授權 | 適用 |
|---|---|---|---|---|---|
| `hunyuan`（本地，預設） | [tencent/Hunyuan-MT-7B](https://huggingface.co/tencent/Hunyuan-MT-7B) | ✅ 原生支援 zh-Hant 目標語言 | 7B，GGUF Q4 約 4–5GB，Apple Silicon 可跑 | Tencent 社群授權（使用前確認） | WMT25 31 組語言對拿下 30 組第一，日/英→中皆強，通用字幕首選 |
| `sakura`（本地，ACGN 特化） | [SakuraLLM/Sakura-GalTransl-7B-v3.7](https://huggingface.co/SakuraLLM/Sakura-GalTransl-7B-v3.7) | ❌ 只輸出簡體 → 必過 OpenCC s2twp | 7B，GGUF 4.25GB 起（6GB VRAM 即可） | CC BY-NC-SA（禁商用） | 日文動畫/遊戲/輕小說語感最道地 |
| `nllb`（本地，極輕量） | [facebook/nllb-200-distilled-600M](https://huggingface.co/facebook/nllb-200-distilled-600M) | ✅ 原生 `zho_Hant` | 0.6B，CPU 可跑 | CC BY-NC | 快速草稿/低資源環境，口語品質較差 |
| `claude`（雲端，高品質） | claude-opus-4-8 或 claude-haiku-4-5 | ✅（prompt 控制） | 無本地需求 | — | 重要作品、需上下文一致性與語氣時 |
| `claude-cli`（雲端，免 API key） | 本機 `claude -p`（Claude Code 訂閱） | ✅（prompt 控制） | 需安裝 Claude Code | — | 有 Claude Code 訂閱、不想另辦 API key 時；品質同 Claude |

本地引擎統一走 OpenAI-compatible endpoint（llama.cpp server / LM Studio / Ollama），
程式端只需一套 chat-completion 呼叫。

成本備註：Claude 其實沒有想像中貴——1 小時影片用 Opus 約 $0.5–1、
用 Haiku 4.5 約 $0.1–0.2，再走 Batches API 可再半價。
策略：**日常用本地 Hunyuan-MT-7B（免費），重要內容用 `--engine claude`。**

## 5. 翻譯設計重點

- **整批帶上下文翻譯**：不要一句一句翻。把字幕以 30–60 句為一個 chunk，用編號 JSON 一次送給 Claude，並附前一 chunk 的最後幾句當上下文 → 用語一致、代名詞正確。
- **結構化輸出**：用 `output_config.format`（JSON schema，`{"1": "...", "2": "..."}`）保證回傳可解析、句數對齊；句數不符自動重試。
- **術語表（glossary）**：可選的 `glossary.yaml`（人名、產品名固定譯法），注入 prompt。
- **字幕長度約束**：prompt 要求每句 ≤ ~18 全形字，必要時容許在後處理階段依標點斷行。
- **成本估計**：1 小時影片約 1 萬~2 萬 tokens 輸入 + 相近輸出，以 Opus 4.8（$5/$25 per 1M tokens）計約 $0.5~1 USD/小時影片，可接受；若要壓成本可用 Batches API（半價）跑非即時任務。

## 6. 專案結構

```
video-translate/
├── PLAN.md
├── pyproject.toml
├── glossary.yaml              # 可選術語表
├── src/video_translate/
│   ├── __main__.py            # CLI 進入點
│   ├── audio.py               # ffmpeg 抽音訊
│   ├── asr.py                 # faster-whisper 辨識 → segments
│   ├── segmenter.py           # 字幕分段/斷行規則
│   ├── translator.py          # Claude API 翻譯（chunk + context + retry）
│   ├── zh_tw.py               # OpenCC s2twp + 簡體字偵測
│   ├── subtitle.py            # SRT/VTT 讀寫、雙語合併
│   └── burn.py                # ffmpeg 燒錄字幕（可選）
└── tests/
    ├── test_zh_tw.py          # 簡體攔截測試（重點！）
    ├── test_segmenter.py
    └── test_subtitle.py
```

## 7. CLI 使用介面（目標）

```bash
# 基本：日文影片 → 繁中 SRT
video-translate input.mp4 --source ja --out output.zh-TW.srt

# 英文、雙語字幕、燒錄
video-translate input.mp4 --source en --bilingual --burn-in output.mp4

# 自動偵測語言（whisper 內建），指定術語表
video-translate input.mp4 --glossary glossary.yaml
```

## 8. 開發階段

### M1 — MVP（可先驗證端到端）
- [ ] ffmpeg 抽音訊 + faster-whisper 辨識（ja/en）
- [ ] Claude 翻譯（單 chunk、JSON 結構化輸出、zh-TW prompt）
- [ ] OpenCC s2twp 後處理 + 簡體字驗證
- [ ] 輸出 SRT
- [ ] CLI：`video-translate <file> --source ja|en`

### M2 — 品質強化
- [ ] chunk 間上下文銜接、術語表
- [ ] 字幕分段規則（每行字數、最短/最長顯示時間、CPS 限制）
- [ ] 簡體殘留自動重翻、句數不符自動重試
- [ ] 雙語字幕、VTT 輸出

### M3 — 體驗與規模
- [ ] 批次處理整個資料夾（可搭配 Batches API 省 50% 成本）
- [ ] 燒錄字幕（ffmpeg subtitles filter，含中文字型設定）
- [ ] 翻譯快取（同一影片重跑不重新計費）
- [ ] （可選）簡易 Web UI

## 9. 翻譯核心程式雛形

```python
import anthropic

client = anthropic.Anthropic()  # 讀 ANTHROPIC_API_KEY

SYSTEM = """你是專業影視字幕翻譯師。將日文或英文字幕翻譯成臺灣正體中文（zh-TW）。
規則：
1. 只能使用繁體中文與台灣慣用詞彙，嚴禁任何簡體字或中國大陸用語
   （例：视频→影片、软件→軟體、信息→資訊、通过→透過、質量(品質意)→品質）。
2. 口語自然、符合字幕閱讀節奏，每句不超過 18 個全形字。
3. 保持原文語氣（敬語、粗俗語、幽默感）。
4. 依編號逐句對應翻譯，不可合併或省略句子。"""

def translate_chunk(lines: dict[str, str], context: str, schema: dict) -> dict[str, str]:
    with client.messages.stream(
        model="claude-opus-4-8",
        max_tokens=64000,
        thinking={"type": "adaptive"},
        system=[{"type": "text", "text": SYSTEM,
                 "cache_control": {"type": "ephemeral"}}],
        output_config={"format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content":
            f"前文脈絡：\n{context}\n\n請翻譯以下字幕（JSON 編號對應）：\n{lines}"}],
    ) as stream:
        msg = stream.get_final_message()
    text = next(b.text for b in msg.content if b.type == "text")
    import json
    return json.loads(text)
```

繁中保證層雛形：

```python
from opencc import OpenCC

_s2twp = OpenCC("s2twp")
_t2s = OpenCC("t2s")

def to_zh_tw(text: str) -> str:
    return _s2twp.convert(text)

def contains_simplified(text: str) -> bool:
    # 若「轉成簡體後不變、但轉成繁體後會變」代表含簡體字
    return _s2twp.convert(text) != text
```

## 10. 桌面 App（PySide6）規劃

### 10.1 使用流程

1. 開啟 App（Dock 中的 .app）→ 主視窗顯示拖放區
2. 把一支或多支影片拖進視窗 → 自動加入工作佇列
3. 每個工作依序執行：抽音訊 → 辨識 → 翻譯 → 繁中驗證 → 輸出 SRT（存到影片旁邊，`同名.zh-TW.srt`）
4. 每列顯示即時進度（階段 + 百分比 + 已翻譯句數），完成後可一鍵「在 Finder 顯示」

### 10.2 架構：UI 與管線嚴格分離

```
src/video_translate/
├── core/                  # 純邏輯，無任何 Qt 依賴（CLI 與 App 共用）
│   ├── audio.py  asr.py  segmenter.py
│   ├── translator/        # engine 抽象
│   │   ├── base.py        # TranslationEngine 介面
│   │   ├── local.py       # OpenAI-compatible endpoint（Ollama/LM Studio）
│   │   └── claude.py      # anthropic SDK
│   ├── zh_tw.py  subtitle.py
│   └── pipeline.py        # run(job, on_progress: Callable) 進度回呼
├── app/                   # PySide6 介面層
│   ├── main.py            # QApplication 進入點
│   ├── main_window.py     # 主視窗：DropZone + JobListView + 設定列
│   ├── drop_zone.py       # QWidget，接受 dragEnter/dropEvent（影片副檔名過濾）
│   ├── job_model.py       # Job dataclass + QAbstractListModel（佇列狀態）
│   ├── worker.py          # QThread worker：從佇列取 job 跑 pipeline，
│   │                      #   以 Signal(progress) 回報 UI（絕不在 UI thread 跑管線）
│   └── settings_dialog.py # 引擎、來源語言、雙語、輸出位置、API key、術語表
└── __main__.py            # CLI 進入點（沿用）
```

- **執行緒模型**：單一 worker QThread + 佇列（ASR 吃滿 CPU/GPU，串行最穩）；
  UI 透過 Qt Signal/Slot 更新，pipeline 的 `on_progress` 回呼在 worker 內 emit signal。
- **取消**：job 之間可取消；ASR 段落間檢查 cancel flag。

### 10.3 設定與狀態

- `QSettings` 保存：引擎、預設語言、雙語開關、輸出資料夾、glossary 路徑
  （Qt 自動對應各平台：macOS plist / Windows 登錄檔 / Linux ini）
- Claude API key 用 `keyring` 套件存入系統金鑰圈，不落明文
  （自動對應 macOS Keychain / Windows Credential Manager / Linux Secret Service）
- 模型與快取目錄用 `platformdirs` 取得，不寫死平台路徑
- 視窗底部狀態列顯示本地引擎健康狀態（偵測 Ollama endpoint 是否有 Hunyuan-MT 模型；
  Ollama 官方 library 沒有這個模型，預設模型名是 HF 直拉的
  `hf.co/mradermacher/Hunyuan-MT-7B-GGUF:Q4_K_M`，原版權重）；
  偵測到 Ollama 在跑但缺模型時**自動 `pull` 並在狀態列顯示下載進度**（每會話對同一
  base_url+model 只嘗試一次；LM Studio 等非 Ollama endpoint 只顯示指引不亂 pull），
  完全未就緒時顯示一鍵指引（啟動 Ollama 或切換 Claude）

### 10.4 打包發布（跨平台：macOS / Windows / Linux）

- 開發期：`uv run python -m video_translate.app`（三平台相同）
- 打包：PyInstaller，各平台產物：
  - macOS → `VideoTranslate.app`（Info.plist 支援拖檔到 Dock 圖示）
  - Windows → `VideoTranslate.exe`（onedir 模式，避免防毒誤判）
  - Linux → AppImage（或直接 `pipx install`）
- PyInstaller 不支援交叉編譯 → 用 **GitHub Actions matrix**（macos-latest /
  windows-latest / ubuntu-latest）在 CI 各自建置與發布 Release
- ffmpeg：偵測系統 PATH，找不到時依平台引導安裝
  （`brew install ffmpeg` / `winget install ffmpeg` / `apt install ffmpeg`）
- whisper 模型：首次執行時下載至 `platformdirs` 資料目錄，UI 顯示下載進度
- GPU 加速：Windows/Linux + NVIDIA 卡自動用 CUDA（faster-whisper 原生支援）、
  Apple Silicon 用 Metal/CPU；引擎端 Ollama 三平台皆支援

### 10.5 App 里程碑

- **A1** ✅（2026-07-13）：主視窗 + 拖放 + 單檔完整跑通 + 進度顯示 + 輸出 SRT；新增第三引擎 claude-cli（走 Claude Code 訂閱，免 API key）
- **A2** ✅（2026-07-13）：多檔佇列（穩定 job_id：移除/取消/重試/清除已完成）、設定對話框（whisper/本地引擎/Claude key 存 keyring/CLI 模型/術語表/格式）、術語表接入管線、VTT 輸出、引擎健康檢查執行緒生命週期修復（segfault 根除）
- **A3** ✅（2026-07-13）：PyInstaller 打包 `dist/VideoTranslate.app`（239MB，arm64，含 `--self-check` 診斷；未簽章，首次右鍵開啟）、字幕燒錄（ffmpeg subtitles filter + PingFang TC，自動偵測 libass 能力並回退 ffmpeg-full）、CLI `--burn-in` 與 App「燒錄影片」選項。
  注意：本機燒錄需 `brew install ffmpeg-full`（Homebrew 精簡版 ffmpeg 無 libass）。
- **A4** ✅（2026-07-14）：UI/UX 重設計 Phase 0–4（依 `docs/uiux-redesign-v2.md`）：設計 token 化並移除 qfluentwidgets、Azure 品牌色、中央舞台狀態機、歡迎頁首次旅程（明確同意＋模型合併下載，取代原「首次啟動精靈」）、本批選項確認條、字幕預覽、佇列持久化、ASR 結果快取、自訂 App icon。
- **A5** ✅（2026-07-15～16）：Windows 支援與強健化：Windows 打包（`VideoTranslate.exe`）與根 README、claude CLI `.cmd` 解析、燒錄 stderr 死鎖修正與中途取消、模型下載完整性驗證、Windows 防睡眠、佇列改右側側欄、`main_window` 拆成多個 controller。
- **A6** ✅（2026-08-05～06）：字階 token 化、統一動效層、Dock icon 批次總進度、打包隨附 ffmpeg、翻譯平行化＋規則式校驗。
  品質／穩定性修正：長片後段掉句（VAD 崩潰偵測重跑＋PyAV 解碼截斷時改用 ffmpeg 後援）、Hunyuan-MT 改用官方中文提示模板、佇列側欄捲軸振盪造成的堆疊溢位崩潰（Qt6Gui `0xC00000FD`）。
- **A7** ✅（2026-12-02）：內置引擎 GPU 加速。PyPI 的 llama-cpp-python 是純 CPU 版，改為在 Windows + NVIDIA 環境下，首次使用時下載官方 llama.cpp CUDA 版 `llama-server`（b12921，約 731 MB，以 sha256 驗證）。以子行程單例執行並委派給 `LocalEngine`，閒置 5 分鐘自動釋放顯存，用 Job Object 防止留下孤兒行程。啟動失敗時自動降級回 CPU。設定頁可關閉；CLI 提供 `--cpu`。實測 271 秒日文影片翻譯時間從 124 秒降到 9 秒。另修既有問題：有 NVIDIA 驅動但沒裝 CUDA Toolkit 的電腦，原本語音辨識會因缺 cuBLAS 直接失敗；現在改從 GPU 元件預載 cuBLAS，讓辨識也能走 GPU，不可用時自動退回 CPU。
- 未做（後續）：Windows/Linux CI matrix 建置（尚無 `.github/workflows`）、Linux 打包、簽章與公證。

## 11. 環境需求

- macOS / Linux，Python 3.11+
- `brew install ffmpeg`
- `pip install faster-whisper anthropic opencc-python-reimplemented srt`
  - Apple Silicon 想加速可另裝 `mlx-whisper`
- 環境變數 `ANTHROPIC_API_KEY`（或 `ant auth login`）
