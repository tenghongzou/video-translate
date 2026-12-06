# 使用條款、免責聲明與隱私說明

最後更新：2026-12-07

使用 VideoTranslate（以下稱「本軟體」）即表示你同意以下條款。本軟體的原始碼依
[Apache License 2.0](LICENSE) 授權；本文件補充說明使用上的責任歸屬、第三方模型條款與資料處理方式，
不限縮 Apache-2.0 授予你的權利。

## 1. 免責聲明

- 本軟體以「現狀」（AS IS）提供，**不附任何明示或默示保證**，包括但不限於適售性、
  特定用途適用性及不侵權之保證（詳見 Apache-2.0 第 7、8 條）。
- 語音辨識與機器翻譯結果**可能有錯誤、遺漏或不當內容**。請勿將字幕用於醫療、法律、
  財務、安全等需要高度正確性的場合，除非已經人工校對。
- 因使用或無法使用本軟體所生之任何直接或間接損害，作者不負賠償責任。

## 2. 內容與著作權責任

- 你須自行確認對所處理的影片擁有合法使用權。本軟體只是工具，**不授予你任何影片、
  音訊或其衍生字幕的權利**。
- 對受著作權保護的作品製作、散布翻譯字幕或燒錄字幕的影片，可能構成改作或公開傳輸，
  須取得權利人同意或符合合理使用等法定例外。相關法律責任由使用者自負。
- 不得使用本軟體從事違法用途，或侵害他人隱私、名譽等權利。

## 3. 第三方模型與服務條款

本軟體**不包含**任何模型權重。模型在你首次使用時由你的電腦直接向原發布者下載，
使用時你須同時遵守各模型或服務的條款：

| 元件 | 用途 | 授權／條款 |
| --- | --- | --- |
| Whisper large-v3（Systran/faster-whisper-large-v3） | 語音辨識 | MIT |
| Tencent Hunyuan-MT-7B（mradermacher/Hunyuan-MT-7B-GGUF） | 內置／Ollama 翻譯引擎預設模型 | Tencent Hunyuan Community License |
| llama.cpp `llama-server` CUDA 版（ggml-org） | 內置引擎 GPU 加速（Windows + NVIDIA） | MIT；附帶的 CUDA runtime 依 NVIDIA 授權 |
| Anthropic Claude API／Claude Code | `claude`、`claude-cli` 引擎 | Anthropic 的服務條款與使用政策 |

### Tencent Hunyuan 模型的使用限制（重要）

依 Tencent Hunyuan Community License Agreement 第 5(a)、5(b) 條，使用預設翻譯模型時，你同意：

1. **地域限制**：該授權**不適用於歐盟、英國及南韓**。位於上述地區的使用者不得使用
   Hunyuan-MT 模型及其輸出，請改用 `claude`、`claude-cli` 引擎，或在設定中指定其他模型。
2. 遵守適用法令（含貿易管制法規）及 Tencent Hunyuan 的
   [可接受使用政策](https://huggingface.co/tencent/Hunyuan-MT-7B/blob/main/License.txt)
   （Acceptable Use Policy，見授權全文附錄 A），包括不得用於軍事用途、傷害他人、
   散布意圖傷害他人的不實資訊、冒用他人身分等。
3. **不得使用 Hunyuan 模型或其輸出結果來改進其他 AI 模型**（Tencent Hunyuan 及其衍生模型除外）。
4. 若你或你的產品月活躍使用者超過 1 億，須另向 Tencent 申請授權。

> Tencent Hunyuan is licensed under the Tencent Hunyuan Community License Agreement,
> Copyright © 2025 Tencent. All Rights Reserved. The trademark rights of "Tencent Hunyuan"
> are owned by Tencent or its affiliate.

本軟體與 Tencent、Anthropic、OpenAI、NVIDIA、FFmpeg 專案均無隸屬或背書關係；
相關名稱與商標屬各自權利人所有。

## 4. 隱私與資料處理

- **不蒐集任何使用資料**：本軟體沒有遙測、分析或回報功能，作者不會收到你的影片、字幕或使用紀錄。
- **本機處理**：使用 `embedded`（內置）或 `local`（本機 Ollama／LM Studio）引擎時，
  影片、音訊與文字全程只在你的電腦上處理。
- **雲端引擎**：使用 `claude` 或 `claude-cli` 引擎時，**語音辨識出的文字（不含影片或音訊）**
  與術語表會傳送給 Anthropic 進行翻譯，資料處理依 Anthropic 的隱私政策與你帳號的設定。
- **網路連線**：本軟體只會連線到以下位置——
  - `huggingface.co`：下載語音辨識與翻譯模型；
  - `github.com`（ggml-org/llama.cpp Releases）：下載 GPU 加速元件；
  - Anthropic API（僅限選用 Claude 引擎時）；
  - 你自己設定的本機端點（如 `http://localhost:11434`）。
- **金鑰保存**：Claude API key 存在作業系統的認證管理器（Windows Credential Manager／
  macOS Keychain），不以明文寫入設定檔。
- 模型、快取與佇列狀態存在使用者資料目錄，可隨時手動刪除。

## 5. 條款變更

本文件可能隨版本更新而修改，以你所使用版本隨附的內容為準。
