# Video Translate 全新改造研究報告（第二輪）

> 由四方設計團隊平行研究彙整：設計總監（改造願景）、UX 設計師（旅程與資訊架構）、視覺設計師（視覺系統）、無障礙審查員（WCAG 稽核）。
> 前提：上一輪三方審查（`docs/uiux-report.html`）之 Phase 0–3 已實作；本輪聚焦「全新改造」而非漸進修補。純研究，未更動任何程式碼。

---

## 0. 執行摘要

四方研究的結論高度收斂於同一個診斷：

> **現在的 UI 長得像開發者對管線的心智模型（DropZone → JobRow → 工具列），而不是使用者對「我要字幕」這件事的心智模型。**

三個最重要的共識：

1. **改造主體採「單一焦點場景式」**（設計總監方向 A）：整個視窗是一台狀態機，依階段切換場景（初次設定 → 空投遞 → 處理中 → 完成），任何時刻只有一個視覺焦點。工程上只換 view 層，JobQueueModel／PipelineWorker／事件架構全部保留。
2. **視覺母語轉向 macOS 原生**：逐步退場 qfluentwidgets（Windows Fluent 語彙），改自建 `tokens.py` + QSS kit。這是對上一輪「原生 → Fluent」路線的**反轉**，設計總監與視覺設計師獨立得出同一結論。
3. **首次啟動旅程重寫是最高商業價值項**：目前首次體驗有「四重訊息互相矛盾」與「兩段式下載只揭露一段」的問題，且存在一個程式邏輯缺口（見 1.1）。應改為「歡迎頁 → 明確同意 → GGUF + whisper 合併下載」的單一敘事。

設計北極星（設計總監）：

> **「把影片丟進來，走開，回來就有台灣繁中字幕。」**
> 一台安靜、可信賴的本地家電，不是一個要學的軟體。
> 四原則：家電感（不展示 whisper/llama.cpp/GGUF 等內部機構）、時間誠實（剩餘時間是主角）、隱私是賣點不是註腳、一眼一件事。
> 對標：CleanShot X / Transmit / Things（正例）；HandBrake（反例——現在的工具列是它的迷你版）。

---

## 1. 不等改造、應立即修正的缺陷（Phase 0）

以下與改造方向無關，是本輪稽核發現的具體缺陷，建議先行修復：

| # | 問題 | 嚴重度 | 位置 |
|---|------|--------|------|
| 0.1 | **來源語言=中文時 SetupCard 死鎖**：`_on_health_result` 在 `lang=="zh"` 時不觸發下載（合理），但 `__init__` 的 SetupCard 仍顯示，卡在「準備下載…」永遠不動 | 高（邏輯缺口） | `main_window.py` |
| 0.2 | **所有按鈕未明確設定 focus policy**：只有 DropZone 與 JobRow 容器設了 StrongFocus；macOS 系統「鍵盤導覽」關閉（預設）時，Tab 可能到不了任何 PushButton/ComboBox/CheckBox——上輪 #2 只做了一半 | 高（WCAG 2.1.1） | 全 app 元件 |
| 0.3 | **設定對話框提示字用 `palette(mid)`**，對比僅約 2.4–2.6:1（需 4.5:1）——上輪 #8 修了佇列卡片、漏了這裡 | 高（WCAG 1.4.3） | `settings_dialog.py:104` |
| 0.4 | **狀態列殘留 emoji（⏳✅⚠️）**，VoiceOver 會唸「沙漏」「白色重勾號」——上輪 #6 宣稱完成但狀態列漏改 | 中 | `main_window.py:760,772,848,901` |
| 0.5 | **`_announce()` 可能是靜默 no-op**：`QAccessibleAnnouncementEvent` 是 Qt 6.8 才有的 API，ImportError 防護意味著 PySide6 < 6.8 時整個 VO 播報無聲失效。應鎖定 PySide6 ≥ 6.8 並實機驗證 | 中 | `main_window.py:43-47` |
| 0.6 | **深色模式 DropZone 虛線框對比不足**：`#767676` 疊深色 window 底（≈#323232）實算 2.82:1（需 3:1）；程式註解宣稱達標但計算基底錯誤 | 中 | `drop_zone.py:27` |
| 0.7 | JobRow 卡片級 VO 摘要缺階段/錯誤內容——加 `setAccessibleDescription(item.stage_text)` 即可 | 中 | `main_window.py:196` |
| 0.8 | GGUF 下載**失敗**只有視覺呈現，無系統通知也無 VO 播報（下載常發生在使用者走開時） | 中 | `_on_gguf_done` else 分支 |
| 0.9 | 拖入被拒絕（非影片檔）時零回饋，`dragEnterEvent` 靜默 ignore | 中 | `drop_zone.py` |
| 0.10 | 「清除已完成」按鈕隱藏時無焦點保護（JobRow 已有的保護模式未套用）；JobListPanel（QScrollArea）成為空的 Tab 落點 | 低 | `main_window.py:632` |
| 0.11 | cancelled 列只有「重試」缺「移除」；取消狀態無任何播報 | 低 | `main_window.py` |
| 0.12 | `humanize_error()` 只涵蓋 httpx/認證錯誤，磁碟滿（Errno 28）等常見 OSError 仍英文直出 | 低 | `worker.py:37` |

無障礙總評：上輪核心阻斷項（拖放鍵盤路徑、VO 命名、狀態色雙主題對比、非視覺通知）**確實已落實且對比計算全數達標**，整體已從「鍵盤使用者無法使用」提升到「可用但有粗糙處」。無 Critical 級阻斷。

---

## 2. UX 研究：旅程摩擦點與資訊架構

### 2.1 首次啟動（最高流失風險區）

- **四重訊息矛盾**：健康檢查失敗同時觸發引擎紅點、狀態列 ⚠️、常駐 InfoBar「翻譯引擎未就緒」（警告語氣）、SetupCard「正在下載，可以先排隊」（安撫語氣）。同一件事、兩種情緒、四個位置，首次使用者無法判斷「這是正常還是壞了」。
- **下載無同意環節**：4.3 GB 自動開始，無磁碟檢查、無時間預估、無「稍後」選項（上輪已提未實作）。
- **兩段式下載只揭露一段**：SetupCard 只講 GGUF，拖檔後才遇到 whisper 數 GB 的第二次漫長等待（0% 進度條掛著），期望被打破兩次。
- **無產品自我介紹**：「完全離線、影片不離開你的電腦」是最大賣點，首啟畫面完全沒說。

### 2.2 日常使用

- **選項快照語意未被溝通**（高）：工具列的語言/雙語/燒錄看起來像即時設定，實際只影響「之後拖入」的檔案；列上也不顯示該 job 用了哪些選項。選錯語言 = 白等數小時。
- **批次狀態層缺席**（高）：總進度只在視窗標題；沒有「3 完成、1 失敗、2 排隊」摘要、沒有整批 ETA、「部分失敗」這個最需要設計的狀態沒有任何專屬呈現；無批次操作（全部取消/重試全部失敗）。
- **完成後無品質驗證入口**（中）：花數小時等待後，唯一驗證翻譯品質的方法是自己開播放器，連「預覽前幾句」都沒有。
- **重試成本過高**：翻譯失敗也要從頭重跑數小時 ASR（ASR 快取為前提，上輪 Phase 4 遺留）。
- 資訊架構錯位:影響「輸入」的選項放在畫面最底部（閱讀順序與操作順序相反）；引擎選單、whisper 模型行話（tiny/base/large-v3）等 ~10 個常駐決策點，對照目標使用者實際只需 3 個決策。

### 2.3 改造版狀態設計矩陣

| 狀態 | 主畫面呈現 | 關鍵動作 |
|------|-----------|---------|
| 首次啟動（未同意下載） | 歡迎頁：價值主張 + 下載規格（兩模型合併、磁碟/時間預估） | 開始下載 / 稍後 |
| 下載中（可排隊） | 合併進度卡（一條敘事）；已排隊列標示「等待模型」 | 暫停 / 重試 |
| 就緒空狀態 | 大 DropZone + 支援格式 + 「輸出的字幕會存在影片旁」 | 拖入 / ⌘O |
| 批次進行中 | 摘要列（k/n、總 ETA）+ 大環形進度 | 取消單項 / 全部取消 |
| 部分失敗 | 結果橫幅「4 完成、1 失敗」+ 失敗列分組 | 重試全部失敗 / 詳情 |
| 全部完成 | 完成場景 + 下一步（播放/資料夾/字幕預覽/再一支） | 清除後回就緒 |
| 引擎異常（非首次下載） | inline banner（唯一警示來源） | 重試 / 前往設定 |

---

## 3. 改造方向決策

設計總監評估了三個方向：

| 方向 | 概念 | 判定 |
|------|------|------|
| **A 投遞口（場景式單焦點）** | QStackedWidget 依階段切換場景，永遠一個焦點；佇列降為一行摘要可展開 | **推薦主體**。認知負荷趨近零、與 persona 精準對齊、模型下載天然成為「場景 0」儀式感 onboarding、只換 view 層（~1.5–2 週） |
| B 工作台（三欄 Dashboard） | Library + Queue + Inspector，含字幕預覽 | 對目標使用者過度設計，一不小心長成 HandBrake（~4–6 週）。**取其基因**：展開式佇列、字幕預覽後期收編 |
| C 隱形家電（menu bar 常駐） | 圖示即進度環，拖檔到 popover | 首次體驗最差、Qt 對 macOS menu bar 客製支援有限。**取其精神**：Dock 進度 badge、丟了就走開 |

**最終建議：A 為主體，預留 B 的佇列基因，收編 C 的通知精神。**

### 改造中絕對不能退步的既有優點

1. UI／pipeline 嚴格分離（core 無 Qt 依賴、單 worker QThread、穩定 job_id 事件）——view 重寫不得侵入
2. closeEvent 執行緒收尾紀律（token 失效、disconnect、wait 順序）
3. 零設定可用（預設 embedded 引擎＋自動偵測語言）
4. GGUF 下載可靠性（單一權威來源、斷點續傳、重試入口、防重複觸發）
5. 非作用中才通知、視窗標題總進度（含節流）、burn-in 略過原因明示
6. 無障礙底線：DropZone 鍵盤三重路徑、accessibleName 帶檔名、按鈕隱藏前焦點轉移、VO 播報、狀態不只靠顏色
7. 雙主題狀態色對比達標（本輪已數學驗證全數合格）
8. 關窗保護、錯誤人話化與換行、⌘, 標準偏好設定位置、檔名中段 elide + tooltip

---

## 4. 視覺系統提案

### 4.1 現況診斷

- **沒有單一 token 來源**：同一個次要文字灰在 `theme.py`、`drop_zone.py`、`main_window.py` 以三種形式各寫一份。
- **語言混血**：狀態色是 Windows 11 Fluent 色（`#005FB8`/`#60CDFF` 是 Win accent 藍），品牌色卻是紫 `#7C5CFC`——處理中的藍與品牌紫互相打架，整體讀起來像 Windows 軟體。
- **元件混用**：同畫面兩種進度條（Fluent ProgressBar vs 原生 QProgressBar）、Fluent 按鈕 vs 原生 MessageBox、`●` 字元當狀態點、列按鈕寬度不一導致右緣跳動。
- 工具列在底部是 macOS 反慣例；深色下 `palette(base)` 與 Fluent 表面色是兩種灰。

### 4.2 路線決策：qfluentwidgets 退場

「Mac 原生感」與 Fluent 是互斥語言，繼續貼皮天花板有限。建議自建 `tokens.py` + QSS kit（估 300–500 行 QSS 覆蓋全部控件），控件換回原生 widget；InfoBar 改自繪 inline banner。**這是對上輪 Phase 3 路線的反轉，是本輪最大的路線變更。**

Qt 能力邊界（設計時繞開）：vibrancy／背景模糊不做（改實色分層）；SF Symbols 不能直接用（自備 1.5px 線性 SVG 圖示集）；reduced-motion 讀不到（所有動效 ≤250ms 且無彈跳）。可以做：Dock 進度（pyobjc `NSApp.dockTile`）、全套 QSS 控件重繪、QPropertyAnimation 動效。

### 4.3 Token 系統（節錄）

```
token                淺色            深色
--bg-window          #F5F5F7         #1E1E20
--bg-surface         #FFFFFF         #2A2A2D
--bg-surface-hover   #F0F0F2         #323235
--border-hairline    rgba(0,0,0,.10)  rgba(255,255,255,.12)
--text-primary       #1D1D1F         #F5F5F7
--text-secondary     #6E6E73         #A1A1A6   (4.9:1 / 5.5:1)
--accent             #6E56CF         #9B8AFB   (5.6:1 / 4.9:1)
--status-running     ＝ accent（處理中改用品牌紫，消除藍紫衝突）
--status-done        #1E7B34         #63D471
--status-error       #C42B1C         #FF7369
--status-warning     #9A6700         #E3B341   (取代刺眼的 #FCE100)
--status-queued      ＝ text-secondary

spacing: 4/8/12/16/20/24（4pt 網格）；radius: control 6 / card 10 / dropzone 14
字階：Title 20pt Semibold／Headline 13 Semibold／Body 13／Callout 12 Semibold／Footnote 12／Caption 11
全系統字（SF Pro + PingFang TC），移除 Segoe 宣告；行高 ≥1.45；數字用等寬 feature 避免跳動
```

### 4.3 元件規範重點

- **進度條一元化**：全 app 一種（高 4px、track hairline、fill accent、120ms 插值平滑；錯誤時 fill 轉紅）。
- **列卡片**：左狀態圖示 16px + 兩行文字（檔名 Headline／階段 Footnote）+ 右側 icon 按鈕（28×28 命中區，tooltip + accessibleName 帶檔名），進度條貼卡片底橫貫。
- **DropZone**：drag-over 時邊框轉 accent 實線 2px + accent-tint 底 + 圖示 1.05 倍放大（150ms）。
- **主視窗構圖**：Header 上移（選項靠近拖放區）、引擎選單撤出主畫面改「狀態膠囊」（合併色點＋狀態列＋InfoBar 三個載體）、移除底部工具列與 QStatusBar、佇列加區段標頭。
- **設定對話框**：macOS 偏好設定式分頁「一般｜翻譯引擎｜進階」；「一般」只留辨識精準度（快/平衡/精準措辭）、輸出格式、術語表；引擎工程參數全收進階。

---

## 5. 整合路線圖

四方建議合併後的分階段路線（各階段可獨立驗收）：

### Phase 0 — 立即修（不等改造，~2–3 天）✅ 已完成
第 1 節全部 12 項；優先序:0.1 死鎖 → 0.2 focus policy → 0.3 對比 → 0.5 鎖 PySide6≥6.8 → 其餘。

### Phase 1 — 地基：tokens.py + QSS kit（~1 週）✅ 已完成
- 色彩/字階/間距/圓角集中 token 化（`tokens.py`），清掉三處重複灰值
- qfluentwidgets 退場落地：控件換原生 + 最小 QSS（macOS 原生渲染即目標樣式）；
  進度條一元化（`widgets.SlimProgressBar`）；`●` 換繪製圖形（`widgets.StatusDot`）；
  InfoBar 換嵌入式 `widgets.InlineBanner`；列按鈕 icon 化（自備 SVG 圖示集 `icons.py`）
- 新色系：處理中=品牌紫、cancelled 黃改琥珀；WCAG 對比以測試常駐把關（test_theme.py）

### Phase 2 — 場景骨架（~1.5–2 週）✅ 已完成（2a + 2b）
- ✅ 場景狀態機：空投遞（DropZone 撐滿）／處理中（ActiveStage 環形進度＋佇列摘要＋取消）／完成（DoneStage 結果摘要＋重試全部失敗＋字幕使用提示）
- ✅ 自繪環形進度（widgets.RingProgress）；Header 上移（任務選項＋引擎狀態點＋短文字＋齒輪）；引擎選單移入設定對話框；移除底部工具列與 QStatusBar；佇列區段標頭（計數＋清除已完成）；佇列非空時整窗接受拖入
- ✅ 現有 model/worker/signal 全部保留接線
- ✅ 2b 首次旅程重寫：WelcomeStage 歡迎頁（價值主張＋隱私賣點＋下載規格＋磁碟檢查）→ 「下載並開始使用」明確同意 → GGUF + whisper 合併下載（步驟 1/2、2/2 敘事，下載期間可先排隊）；「稍後再說」走 banner「下載模型」入口；whisper 下載收編進 model_store 同一套可取消/可續傳/檔案鎖下載器，pipeline 首次轉錄的「0% 假死」一併根治（改為真實 bytes 進度）

### Phase 3 — 時間誠實與批次層（~1 週）✅ 已完成
- ✅ 剩餘時間估算（上一輪已有）；敘事式階段文案（「正在聽取語音 12:30 / 45:00」「正在翻譯 42/120 句」）
- ✅ 「本批選項」確認條：拖入後 info 橫幅顯示本批設定＋「更改本批選項…」（重排仍在等待中的列）；等待列帶出非預設選項——修「選錯白等數小時」
- ✅ 批次摘要（第 k/n 支＋排隊數，Phase 2a）；「全部取消」；「重試全部失敗」與部分失敗場景（Phase 2a）
- ✅ 完成列「播放」（播放器自動載入旁邊的 .srt）＋「在資料夾顯示」＋完成場景使用提示
- ✅ Dock 圖示 badge（未完成件數，Qt setBadgeNumber）

### Phase 4 — 品質閉環與長線（可後做）🔶 部分完成
- ✅ 字幕前 10 句預覽（完成列「預覽」icon 鈕 → 對話框；srt/vtt 皆支援）
- ✅ 佇列持久化：關窗改「暫停並結束？下次開啟自動繼續」敘事；未完成工作存
  pending_queue.json，開窗自動恢復＋info 橫幅；影片被移走的項目無聲略過
- ✅ 錯誤對照表擴充（Phase 0 已做：OSError/HTTP 狀態碼）
- ✅ ASR 快取（core/asr_cache）：重試命中快取顯示「使用先前的辨識結果，
  直接從翻譯階段續跑」；LRU 保留 20 份
- ✅ App icon（scripts/make_icon.py：膠框＋字幕條、Azure 漸層 → .icns）
- ✅ 佇列側欄（方向 B 基因的落地形態，取代原規劃的展開式清單）：
  佇列移到右側 260px 側欄，auto（≥2 支自動滑出）／檢視選單＋Ctrl+L
  手動切換（偏好持久化）；error/cancelled 列強制顯示（逐檔重試/移除
  入口只在列上）；單支維持單焦點、主舞台進度環不再被清單擠壓

### 驗收方法（無障礙）
系統「鍵盤導覽」開/關各走一輪純 Tab 全流程；VoiceOver 實走「拖入→處理→失敗→重試→完成」；Accessibility Inspector 查 AX tree；深淺色 Digital Color Meter 抽測邊緣色值；系統文字放大至最大驗版面。

---

## 6. 需要拍板的兩個決策

1. **改造主體方向**：建議方向 A（場景式單焦點）。若重度批次使用者比想像多，可考慮 B，但成本 2–3 倍且首次體驗變複雜。
2. **qfluentwidgets 是否退場**：建議退場（設計總監與視覺設計師獨立同結論）。若保留，token 系統仍可套用，但 macOS 原生感天花板明顯較低。

---

*本報告彙整自四份獨立子報告（設計總監願景提案、UX 旅程研究、視覺系統稽核、無障礙 WCAG 稽核），2026-07-14。*
