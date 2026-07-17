"""Claude 引擎：anthropic SDK，chunk 整批翻譯 + structured outputs。"""

from __future__ import annotations

import json
import os
import threading

import anthropic

from ..types import EngineSettings
from .base import TranslationEngine, TranslationError

_MAX_TOKENS = 64000

SYSTEM_PROMPT = """你是專業影視字幕翻譯師。將日文或英文字幕翻譯成臺灣正體中文（zh-TW）。
規則：
1. 只能使用繁體中文與台灣慣用詞彙，嚴禁任何簡體字或中國大陸用語
   （例：视频→影片、软件→軟體、信息→資訊、通过→透過）。
2. 口語自然、符合字幕閱讀節奏，每句不超過 18 個全形字。
3. 保持原文語氣（敬語、粗俗語、幽默感）。
4. 依編號逐句對應翻譯，不可合併或省略句子。"""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "translations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["translations"],
    "additionalProperties": False,
}


def number_lines(lines: list[str]) -> str:
    """原文行編號組裝：`1. xxx\\n2. xxx`。"""
    return "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1))


def build_user_message(
    lines: list[str],
    *,
    context: str = "",
    glossary: dict[str, str] | None = None,
) -> str:
    """組 user message：術語表（可選）＋前文脈絡（可選）＋編號原文行。"""
    parts: list[str] = []
    if glossary:
        terms = "\n".join(f"- {src} → {dst}" for src, dst in glossary.items())
        parts.append(f"術語表（必須遵守）：\n{terms}")
    if context:
        parts.append(f"前文脈絡：\n{context}")
    parts.append(f"請翻譯以下字幕（依編號逐句對應）：\n{number_lines(lines)}")
    return "\n\n".join(parts)


def parse_translations(text: str, expected: int) -> list[str]:
    """解析 structured output 的 JSON，並驗證行數必須等於 expected。"""
    try:
        translations = json.loads(text)["translations"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise TranslationError(f"無法解析 Claude 回應 JSON：{exc}") from exc
    if not isinstance(translations, list) or len(translations) != expected:
        got = len(translations) if isinstance(translations, list) else "非陣列"
        raise TranslationError(f"譯文行數不符：預期 {expected}，得到 {got}")
    return [str(t) for t in translations]


class ClaudeEngine(TranslationEngine):
    """Claude API 翻譯引擎（帶上下文與術語表的整批翻譯）。"""

    name = "claude"
    # anthropic client 底層是 httpx，並發請求安全；批間脈絡的品質讓步
    # 見 pipeline._translate
    chunk_concurrency = 4

    def __init__(self, settings: EngineSettings) -> None:
        self._settings = settings
        self._client: anthropic.Anthropic | None = None  # lazy，首次翻譯才建
        self._client_lock = threading.Lock()  # 平行 chunk 下首次建立防競態

    def _get_client(self) -> anthropic.Anthropic:
        with self._client_lock:
            if self._client is None:
                if self._settings.claude_api_key:
                    self._client = anthropic.Anthropic(api_key=self._settings.claude_api_key)
                else:
                    self._client = anthropic.Anthropic()  # 交由 SDK 環境解析
            return self._client

    def translate_chunk(
        self,
        lines: list[str],
        *,
        source_lang: str,
        context: str = "",
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        user_message = build_user_message(lines, context=context, glossary=glossary)
        # _call 的失敗（網路/額度/無效 key）直接外拋：帶「行數要求」重試
        # 對 API 錯誤毫無意義，永久性錯誤（401）還會白付一次請求；
        # 暫時性網路錯誤 anthropic SDK 內部已有重試
        text = self._call(user_message)
        try:
            return parse_translations(text, len(lines))
        except TranslationError:
            # 只有解析失敗/行數不符才重試一次，明確指出行數要求
            retry_message = (
                f"{user_message}\n\n"
                f"注意：translations 陣列長度必須恰好為 {len(lines)}，"
                f"逐句對應原文編號，不可合併或省略。"
            )
            return parse_translations(self._call(retry_message), len(lines))

    def _call(self, user_message: str) -> str:
        """送出一次請求，回傳第一個 text block 的內容。"""
        client = self._get_client()
        try:
            with client.messages.stream(
                model=self._settings.claude_model,
                max_tokens=_MAX_TOKENS,
                system=[
                    {
                        "type": "text",
                        "text": SYSTEM_PROMPT,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                output_config={"format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
                messages=[{"role": "user", "content": user_message}],
            ) as stream:
                message = stream.get_final_message()
        except anthropic.AnthropicError as exc:
            raise TranslationError(f"Claude API 呼叫失敗：{exc}") from exc
        for block in message.content:
            if block.type == "text":
                return block.text
        raise TranslationError("Claude 回應中沒有 text block")

    def health_check(self) -> tuple[bool, str]:
        # 不實際打 API，只確認 key 可解析
        if self._settings.claude_api_key or os.environ.get("ANTHROPIC_API_KEY"):
            return True, "Claude API key 已設定"
        return False, "找不到 Claude API key，請設定 ANTHROPIC_API_KEY 或在設定中填入"
