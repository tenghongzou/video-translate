"""翻譯引擎介面契約。"""

from __future__ import annotations

from abc import ABC, abstractmethod


class TranslationError(Exception):
    """翻譯失敗（重試耗盡後由 pipeline 決定如何呈現）。"""


class TranslationEngine(ABC):
    """所有引擎實作此介面。實作不得回傳與輸入行數不符的結果。"""

    name: str = "base"

    # >1 表示 translate_chunk 執行緒安全、pipeline 可同時送多批
    # （代價：批間脈絡改用原文尾行，見 pipeline._translate）
    chunk_concurrency: int = 1

    @abstractmethod
    def translate_chunk(
        self,
        lines: list[str],
        *,
        source_lang: str,
        context: str = "",
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        """翻譯一批字幕行，回傳等長的譯文 list（台灣繁體中文）。

        source_lang: "ja" | "en"（pipeline 保證不會傳 "auto" 進來）
        context: 前一批的最後幾句譯文，供銜接語氣；可為空字串
        """

    def health_check(self) -> tuple[bool, str]:
        """回傳 (是否可用, 說明訊息)。預設視為可用。"""
        return True, "ok"

    def close(self) -> None:
        """釋放引擎持有的資源（HTTP 連線等）。預設 no-op；可重複呼叫。"""
