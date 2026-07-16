"""Fallback 組合引擎：主引擎沒翻出來的句子改用備援引擎補翻。

Claude 系引擎遇到無法翻譯的句子時會以原文回填（設計行為），
這裡偵測「譯文＝原文」的句子，交給備援（本地 Hunyuan-MT）重翻；
備援不可用或失敗時保留主引擎結果，不影響整體流程。
"""

from __future__ import annotations

import re

from .base import TranslationEngine, TranslationError

_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")


def _looks_untranslated(line: str) -> bool:
    """「譯文＝原文」是否真的可疑（需要備援重翻）。

    純數字、極短句（OK、嗯）、人名縮寫等原文即合法譯文，送備援
    只是浪費推論、還可能把正確結果改壞。判斷依據：
    - 含日文假名 → 譯文不可能與原文相同，一定沒翻
    - 拉丁字母的詞達兩個以上（一句英文）→ 視為沒翻
    - 其他（漢字借用、數字、符號）→ 原文即譯文屬合法
    """
    text = line.strip()
    if len(text) < 4:
        return False
    if any(0x3040 <= ord(c) <= 0x30FF for c in text):
        return True
    return len(_LATIN_WORD.findall(text)) >= 2


class FallbackEngine(TranslationEngine):
    name = "fallback"

    def __init__(self, primary: TranslationEngine, secondary: TranslationEngine) -> None:
        self._primary = primary
        self._secondary = secondary
        self._secondary_ok: bool | None = None  # 首次用到時 health check 一次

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
            if src == dst and _looks_untranslated(src)
        ]
        if not pending or not self._secondary_available():
            return out
        try:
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
