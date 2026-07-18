"""本地引擎：OpenAI-compatible endpoint（Ollama / LM Studio / llama.cpp server）。

Hunyuan-MT 是逐段翻譯模型，因此逐行送 request，不帶 context/glossary。
行與行彼此獨立，批內以執行緒池並發送出（httpx.Client 執行緒安全）；
伺服器端沒開並發（如 Ollama 的 OLLAMA_NUM_PARALLEL）時只是排隊，無害。
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..types import EngineSettings
from .base import TranslationEngine, TranslationError

_TIMEOUT = 120.0
_MAX_RETRIES = 2  # 失敗後再試 2 次，退避 1s / 2s
_LINE_CONCURRENCY = 4  # 批內並發行數（對齊 Ollama 預設的 NUM_PARALLEL）

# Hunyuan-MT 官方逐段翻譯 prompt。官方分兩個模板：語言對含中文用中文模板，
# 不含中文才用英文模板（"Translate the following segment into ..."）。
# 目標是繁中，須用中文模板；台灣用語不靠 prompt 硬求，verify 階段的
# to_zh_tw 會統一處理
_PROMPT_TEMPLATE = "把下面的文本翻译成繁體中文，不要额外解释。\n\n{text}"

# Hunyuan-MT 官方建議推論參數（embedded.py 共用）。top_k/repeat_penalty
# 非 OpenAI 標準欄位：llama.cpp server / LM Studio 認得，Ollama 的
# OpenAI 相容層會忽略未知欄位，無害
SAMPLING = {"temperature": 0.7, "top_k": 20, "top_p": 0.6, "repeat_penalty": 1.05}

# 模型偶爾會加的前綴（如「翻譯：」）
_PREFIX_RE = re.compile(r"^(?:翻譯|譯文|翻译|译文|Translation)\s*[:：]\s*")

# 模型偶爾會把整句包進引號
_QUOTE_PAIRS = (("「", "」"), ("『", "』"), ("“", "”"), ('"', '"'), ("'", "'"))


def build_prompt(text: str) -> str:
    """組出送給模型的 prompt。"""
    return _PROMPT_TEMPLATE.format(text=text)


def clean_response(text: str) -> str:
    """清理模型回應：去頭尾空白、剝除「翻譯：」類前綴與包覆引號。"""
    out = text.strip()
    out = _PREFIX_RE.sub("", out).strip()
    for left, right in _QUOTE_PAIRS:
        if len(out) > 2 and out.startswith(left) and out.endswith(right):
            out = out[len(left) : -len(right)].strip()
            break
    return out


# 譯文長度上限：max(80, 倍數 × 原文長)。逐段模型拿到破碎輸入（如句尾
# 碎片「translation.」）會離題寫解釋長文，爆長輸出一律視為離題
_MAX_GROWTH = 4


def sanitize_translation(raw: str, source: str) -> str:
    """清理模型回應並防離題：摺疊換行（字幕必須單行）、
    空回應或爆長輸出一律退回原文。"""
    cleaned = " ".join(clean_response(raw).split())
    if not cleaned or len(cleaned) > max(80, _MAX_GROWTH * len(source)):
        return source
    return cleaned


class LocalEngine(TranslationEngine):
    """走 {base_url}/chat/completions 的本地翻譯引擎。"""

    name = "local"

    def __init__(
        self, settings: EngineSettings, transport: httpx.BaseTransport | None = None
    ) -> None:
        # transport 供測試注入 MockTransport（比照 ollama.py），正常使用留 None
        self._settings = settings
        self._client = httpx.Client(
            base_url=settings.local_base_url, timeout=_TIMEOUT, transport=transport
        )

    def translate_chunk(
        self,
        lines: list[str],
        *,
        source_lang: str,
        context: str = "",
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        # 逐段模型：一行一個 request；context/glossary 保留於介面但不使用。
        # 行間獨立故並發送出；map 保序，任一行的 TranslationError 直接外拋
        if len(lines) <= 1:
            return [self._translate_line(line) for line in lines]
        with ThreadPoolExecutor(max_workers=min(_LINE_CONCURRENCY, len(lines))) as pool:
            return list(pool.map(self._translate_line, lines))

    def _translate_line(self, line: str) -> str:
        payload = {
            "model": self._settings.local_model,
            "messages": [{"role": "user", "content": build_prompt(line)}],
            **SAMPLING,
        }
        last_error: Exception | None = None
        for attempt in range(_MAX_RETRIES + 1):
            try:
                resp = self._client.post("/chat/completions", json=payload)
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"] or ""
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                last_error = exc
                if attempt < _MAX_RETRIES:
                    time.sleep(2**attempt)  # 1s、2s
                continue
            return sanitize_translation(content, line)  # 空回應/離題以原文 fallback
        raise TranslationError(
            f"自訂引擎翻譯失敗（{self._settings.local_base_url}）：{last_error}"
        ) from last_error

    def close(self) -> None:
        self._client.close()

    def health_check(self) -> tuple[bool, str]:
        try:
            resp = self._client.get("/models")
            resp.raise_for_status()
        except httpx.HTTPError:
            return False, "無法連線到自訂 API 端點，請確認服務（如 Ollama）已啟動並已準備模型"
        model = self._settings.local_model
        try:
            ids = [str(m.get("id", "")) for m in resp.json().get("data", [])]
        except (ValueError, AttributeError, TypeError):
            ids = []
        # 精確比對模型 id（或帶 tag 的變體，llama3 ↔ llama3:latest）；
        # 舊的「子字串出現在整段回應」會被短模型名誤判為存在
        if any(i == model or i.startswith(f"{model}:") for i in ids):
            return True, f"自訂引擎就緒（模型：{model}）"
        return False, f"自訂引擎已連線，但找不到模型 {model}，請先準備模型（如 ollama pull）"
