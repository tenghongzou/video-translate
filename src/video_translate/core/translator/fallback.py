"""Fallback 組合引擎：主引擎沒翻出來的句子改用備援引擎補翻。

Claude 系引擎遇到無法翻譯的句子時會以原文回填（設計行為），
這裡偵測「譯文＝原文」的句子，交給備援（本地 Hunyuan-MT）重翻；
備援不可用或失敗時保留主引擎結果，不影響整體流程。
"""

from __future__ import annotations

import threading

from ..lint import looks_untranslated
from .base import TranslationEngine, TranslationError


class FallbackEngine(TranslationEngine):
    name = "fallback"

    def __init__(self, primary: TranslationEngine, secondary: TranslationEngine) -> None:
        self._primary = primary
        self._secondary = secondary
        self._secondary_ok: bool | None = None  # 首次用到時 health check 一次
        # pipeline 依 chunk_concurrency 平行呼叫 translate_chunk：主引擎
        # 執行緒安全（宣告了 >1 才會平行），但備援可能是 EmbeddedEngine
        # （llama.cpp 單一實例不可並發推論），補翻一律序列化
        self._secondary_lock = threading.Lock()

    @property
    def chunk_concurrency(self) -> int:  # type: ignore[override]
        return getattr(self._primary, "chunk_concurrency", 1)

    def translate_chunk(
        self,
        lines: list[str],
        *,
        source_lang: str,
        context: str = "",
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        out = self._primary.translate_chunk(
            lines, source_lang=source_lang, context=context, glossary=glossary
        )
        pending = [
            i
            for i, (src, dst) in enumerate(zip(lines, out))
            if src == dst and looks_untranslated(src)
        ]
        if not pending or not self._secondary_available():
            return out
        try:
            with self._secondary_lock:
                retry = self._secondary.translate_chunk(
                    [lines[i] for i in pending], source_lang=source_lang, glossary=glossary
                )
        except TranslationError:
            return out  # 備援也失敗：保留原文，不讓整個 chunk 掛掉
        for i, text in zip(pending, retry):
            out[i] = text
        return out

    def _secondary_available(self) -> bool:
        if self._secondary_ok is None:
            try:
                self._secondary_ok = self._secondary.health_check()[0]
            except Exception:  # noqa: BLE001
                self._secondary_ok = False
        return self._secondary_ok

    def health_check(self) -> tuple[bool, str]:
        return self._primary.health_check()

    def close(self) -> None:
        self._primary.close()
        self._secondary.close()
