"""共用型別契約 — core 與 app 都依賴此模組，勿隨意變更簽名。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

# 進度回呼：(stage, done, total, detail)
# stage ∈ {"transcribe", "translate", "verify", "write", "burn"}
ProgressCallback = Callable[[str, int, int, str], None]

# 取消檢查：回傳 True 表示應中止（pipeline 應丟出 JobCancelled）
CancelCheck = Callable[[], bool]

STAGES = ("transcribe", "translate", "verify", "write", "burn")

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts", ".flv"}


class JobCancelled(Exception):
    """使用者取消工作。"""


@dataclass
class Segment:
    """一句字幕：時間（秒）＋原文＋譯文。"""

    start: float
    end: float
    text: str
    translation: str | None = None


@dataclass
class Job:
    video_path: Path
    source_lang: str = "auto"  # "ja" | "en" | "zh" | "auto"（zh 免翻譯，僅轉台灣繁體）
    # 與 CLI／GUI 的預設一致（embedded＝內置引擎，免安裝）
    engine: str = "embedded"  # "embedded" | "local" | "claude" | "claude-cli"
    bilingual: bool = False
    burn_in: bool = False  # True → 額外輸出燒錄字幕的影片（同名 .zh-TW.mp4）
    output_path: Path | None = None
    glossary_path: Path | None = None

    def resolved_output_path(self) -> Path:
        if self.output_path is not None:
            return self.output_path
        return self.video_path.with_name(self.video_path.stem + ".zh-TW.srt")


@dataclass
class EngineSettings:
    """翻譯引擎設定（app 的設定頁與 CLI 參數都映射到這裡）。"""

    local_base_url: str = "http://localhost:11434/v1"  # Ollama / LM Studio
    # Ollama 官方 library 沒有 Hunyuan-MT，預設走 HF 直拉的原版權重 GGUF
    local_model: str = "hf.co/mradermacher/Hunyuan-MT-7B-GGUF:Q4_K_M"
    claude_model: str = "claude-opus-4-8"
    claude_api_key: str | None = None  # None → 交由 anthropic SDK 環境解析
    claude_cli_model: str = "haiku"  # claude -p 的 --model（haiku/sonnet/opus 或完整 ID）
    whisper_model: str = "large-v3"
    # 內置引擎：llama-cpp-python 直接載入 GGUF，免安裝 Ollama
    embedded_repo: str = "mradermacher/Hunyuan-MT-7B-GGUF"
    embedded_filename: str = "Hunyuan-MT-7B.Q4_K_M.gguf"
    # 內置引擎在可用時（Windows + NVIDIA GPU + 已下載 GPU 元件）改走 CUDA 版
    # llama-server 子行程；False 或不可用時維持 llama-cpp-python（CPU）
    embedded_gpu: bool = True
