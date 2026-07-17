# ffmpeg 隨包研究報告

> 2026-07-17。五個方向並行研究（授權、Windows 建置、macOS 建置、打包整合、PyAV 替代），
> 關鍵主張均經獨立查證代理人以一手來源（官方文件、license 文本、本機實測）交叉驗證。
> 結論已落地：見 `scripts/fetch_ffmpeg.py` 與 `packaging/README.md`。

## TL;DR

**隨包 GPL build、零程式碼行為改動**：

| 平台 | 來源 | 大小 | 內容 |
| --- | --- | --- | --- |
| Windows x64 | gyan.dev essentials 8.1.2（GitHub 鏡像 GyanD/codexffmpeg） | ffmpeg.exe 97 MB | libass + libx264，GPLv3 |
| macOS arm64 | martin-riedl.de release 8.1.2 | ffmpeg 65.6 MB | libass + x264/x265，GPLv3 |

- **App 不會被 GPL 感染**：subprocess 呼叫獨立執行檔屬 FSF 明文的 mere aggregation
  （[GPL FAQ](https://www.gnu.org/licenses/gpl-faq.html#MereAggregation)）。
- **GPL 隨包不是新增負擔**：專案透過 PyAV wheel（av 18.0.0）**現在就已在散布**
  GPL 的 `libx264-165.dll` / `libx265.dll`（實測 `.venv/Lib/site-packages/av.libs/`），
  再帶一支 GPL ffmpeg.exe 不引入新的授權類別。
- **ffprobe 不帶**：app 只用它取片長且失敗僅影響進度顯示，改用已內建的 PyAV
  讀 `container.duration` 即可，省 97 MB。
- 義務三件事：附 GPL 授權全文與版權聲明（`packaging/licenses/`）、
  提供對應原始碼連結、註明版本與未修改。

## 為什麼需要 ffmpeg、需要什麼能力

- 只有「燒錄字幕」（`core/burn.py`）需要外部 ffmpeg：`subtitles` filter，**必須含 libass**。
- ASR 音訊解碼走 faster-whisper 內建的 PyAV，與此無關。
- `burn.py` 未指定 `-c:v`，mp4 輸出由 ffmpeg 依 muxer 預設挑編碼器：
  `movenc.c` 的 `.video_codec = CONFIG_LIBX264_ENCODER ? H264 : MPEG4`——
  **含 libx264 的 build 預設就是 libx264；LGPL build（無 x264）會退到 MPEG-4 Part 2**（畫質/相容性差）。
  這是選 GPL build 而非 LGPL build 的工程主因：零程式碼改動。

## 授權結論（主張全數經查證確認）

1. **subtitles filter 可以進 LGPL build**：`vf_subtitles` 不在 FFmpeg `LICENSE.md` 的
   GPL 元件清單；libass 是 ISC 授權，configure 中位於 `EXTERNAL_LIBRARY_LIST`
   而非 `EXTERNAL_LIBRARY_GPL_LIST`。（將來要換 LGPL 路線時燒錄功能不受影響。）
2. **mere aggregation**：命令列參數＋檔案輸出的獨立行程，FSF FAQ 明文屬
   separate programs，App 本身不須 GPL 化。但**散布 ffmpeg 二進位本身**觸發
   GPL §3 義務：授權全文、對應原始碼（或書面 offer）、修改聲明。
3. **openh264 陷阱**：Cisco 的專利費代付**只涵蓋 Cisco 官方預編譯 binary**
   （openh264.org FAQ 原文），自行編進 ffmpeg 散布不受保護——別走這條。
4. **H.264 專利實務**：Via-LA AVC 對編解碼產品年出貨 10 萬套以下免權利金
   （官網費表 "first 1 to 100,000 units $0.00"）；美國最後一件池內專利
   US 7826532 於 2027-11-29 到期。免費小量桌面 App 實務風險低。
   注意：舊制「免費網路影片終身免權利金」條款在 2026 新分級費率下**未確認存續**，不要引用。
5. **PyAV wheel 已含 GPL 二進位**：pyav-ffmpeg 的 patch 把 libx264/x265 從
   configure 的 GPL 清單搬走以繞過檢查，avutil 因此自報 LGPLv3，
   但 x264/x265 上游 COPYING 均為 GPL v2——patch 改不了授權，
   **散布 av wheel 即散布 GPL 二進位**。本專案的授權聲明義務其實早已存在。

## Windows 建置來源比較（實測下載驗證）

| Build | ffmpeg.exe | libass | libx264 | 授權 | 釘選 |
| --- | --- | --- | --- | --- | --- |
| **gyan essentials 8.1.2**（採用） | 97.2 MB | ✅ | ✅ | GPLv3 | 永久版本化 URL + 官方 .sha256 + GitHub 鏡像 |
| BtbN win64-lgpl | 108.3 MB | ✅ | ❌（mp4 預設退 mpeg4！） | LGPLv3 | 月底 autobuild tag 長期保留；每日 tag 僅 ~14 天 |
| BtbN win64-gpl | 137.2 MB | ✅ | ✅ | GPLv3 | 同上 |
| gyan full | 231.3 MB | ✅ | ✅ | GPLv3 | 多 40 餘個本 app 無用的庫，不考慮 |

- 靜態版 import table 只列 Windows 系統 DLL/UCRT（objdump 實測），單檔部署可行。
- libass 在 Windows 走 **DirectWrite**（"Using font provider directwrite (with GDI)"），
  中文字型 fallback 實測正常，不需 fontconfig 設定檔。
- gyan.dev 本站下載極慢（~50 KB/s），CI 用 GitHub 鏡像
  [GyanD/codexffmpeg](https://github.com/GyanD/codexffmpeg)（檔案 SHA256 與官網公布值實測一致）。

## macOS 建置來源比較

| 來源 | arm64 | libass | 授權 | 評價 |
| --- | --- | --- | --- | --- |
| **martin-riedl.de**（採用） | ✅ | ✅ | GPL | 唯一及格：版本釘選 URL + .sha256、binary 已簽章、建置腳本開源（git.martin-riedl.de） |
| evermeet.cx | ❌（明言不做） | ✅ | GPL | 死路：只出 Intel，Rosetta 前景不可靠 |
| osxexperts.net | ✅ | ✅ | GPL | 未簽章、URL 不可長期釘選、建置不透明 |
| 自建 LGPL（libass + h264_videotoolbox） | ✅ | ✅ | LGPL | configure 已證實可行（videotoolbox 不在 GPL 清單），但需自建管線——閉源商用時再走 |

簽章/公證注意（將來上 Developer ID 時）：

- bundle 內所有 Mach-O 必須用**自家憑證重簽**（hardened runtime + secure timestamp），
  不能沿用 Riedl 的簽章；PyInstaller 的 `codesign_identity` 會自動處理 `binaries` 收進的檔案。
- 執行檔要放 `Contents/Frameworks` 或 `Contents/MacOS`，**不可放 `Resources`**。
- Homebrew 現況確認：精簡版 `ffmpeg` 8.1.2_1 無 libass；`ffmpeg-full` keg-only 含
  libass 0.17.5——`burn.py` 寫死的 `/opt/homebrew/opt/ffmpeg-full` fallback 路徑仍準確，隨包後留作備援。

## PyInstaller 整合要點

- 外部執行檔放 spec 的 `binaries=[(src, ".")]`，**不是 `datas`**——
  binaries 會做相依掃描，macOS 打包時才會被自動（ad-hoc 或指定 identity）重簽。
- 執行期定位一律用 `sys._MEIPASS`：onedir 指向 `_internal`；
  PyInstaller 6+ 的 .app 指向 `Contents/Frameworks`，
  而 `Path(sys.executable).parent` 是 `Contents/MacOS`——**兩者不同，用後者拿不到檔案**。
- pip 套件途徑（imageio-ffmpeg 等）不採用：查證時發現其 mac wheel 並非宣稱的
  gyan build（實為 osxexperts 型 build），組態無文件保證，升版可能變動。

## 被否決的路線

- **純 PyAV 燒錄**：本機實測 av 18.0.0 的 468 個 filter 無 `subtitles`/`ass`/`drawtext`
  （官方 build 明確 `--disable-libfreetype --disable-libfontconfig`、無 libass），
  官方亦無含 libass 的變體 wheel。自建 wheel 維護成本過高。
  （備案：PyAV 解碼 + Pillow 逐幀合成 + libx264/nvenc 編碼在 API 層面驗證可行
  （`add_stream_from_template` 存在、libx264 實測可編碼），適合未來想完全去掉外帶
  ffmpeg 時再評估，ASS 進階樣式無法保真。）
- **LGPL build 隨包**：燒錄功能沒問題，但必須改 `burn.py` 明確指定編碼器並做
  fallback 鏈（h264_nvenc → qsv/amf → videotoolbox → mpeg4）。既然 GPL 二進位
  已隨 PyAV 在散布，現階段沒有理由付這個工程成本。閉源商用時再啟動。
- **首次執行下載**（沿用模型下載機制）：installer 不膨脹、義務最輕，是合理備選；
  但首次燒錄需網路、要維護下載/續傳/防毒誤判處理。體積換便利性，目前選隨包。

## 落地釘選（見 `scripts/fetch_ffmpeg.py`）

| 平台 | URL | SHA-256 |
| --- | --- | --- |
| Windows | `github.com/GyanD/codexffmpeg/releases/download/8.1.2/ffmpeg-8.1.2-essentials_build.zip`（備援 gyan.dev 同名） | `db580001caa24ac104c8cb856cd113a87b0a443f7bdf47d8c12b1d740584a2ec` |
| macOS arm64 | `ffmpeg.martin-riedl.de/download/macos/arm64/1783011502_8.1.2/ffmpeg.zip` | `ef1aa60006c7b77ce170c1608c08d8e4ba1c30c5746f2ac986ded932d0ac2c3c` |

升版程序：改 `scripts/fetch_ffmpeg.py` 的 URL＋SHA256 常數（雜湊取自官方 `.sha256`
sidecar），跑一次 fetch 確認能下載解壓，更新 `packaging/licenses/THIRD-PARTY-NOTICES.md`
的版本號，重新打包。
