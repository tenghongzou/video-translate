"""譯文校驗規則：偵測需要重翻的字幕行。

品質加分項——偵測結果只用來決定「要不要花一次重翻」，誤判的代價是
一次多餘的推論或錯過一次補救，都不致命，因此規則刻意保守（寧漏勿殺）。
被 pipeline._verify 與 translator/fallback.py 共用。
"""

from __future__ import annotations

import re
import unicodedata

_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")

# 譯文顯示寬度上限（全形＝1）。翻譯 prompt 要求 18 全形字，但輕微超標
# 重翻也未必更短；此處只抓明顯失控（模型把多句併一行或寫起解釋）的行
_MAX_WIDTH = 30

# 短句（嗯、OK…）重複與「原文即譯文」皆屬正常，不視為問題
_MIN_SUSPECT_LEN = 4


def looks_untranslated(line: str) -> bool:
    """「譯文＝原文」是否真的可疑（需要重翻）。

    純數字、極短句（OK、嗯）、人名縮寫等原文即合法譯文，重翻
    只是浪費推論、還可能把正確結果改壞。判斷依據：
    - 含日文假名 → 譯文不可能與原文相同，一定沒翻
    - 拉丁字母的詞達兩個以上（一句英文）→ 視為沒翻
    - 其他（漢字借用、數字、符號）→ 原文即譯文屬合法
    """
    text = line.strip()
    if len(text) < _MIN_SUSPECT_LEN:
        return False
    if any(0x3040 <= ord(c) <= 0x30FF for c in text):
        return True
    return len(_LATIN_WORD.findall(text)) >= 2


def display_width(text: str) -> float:
    """顯示寬度：全形（CJK 等 W/F）算 1、半形算 0.5。"""
    return sum(1.0 if unicodedata.east_asian_width(c) in "WF" else 0.5 for c in text)


def find_issues(
    source: str,
    translation: str,
    *,
    prev: tuple[str, str] | None = None,
    glossary: dict[str, str] | None = None,
) -> list[str]:
    """回傳譯文的問題代碼列表；空 list 表示通過。

    prev：前一行的 (原文, 譯文)，用於偵測模型循環輸出（不同原文
    卻產出相同譯文）。glossary：僅在引擎確實吃術語表時才傳入——
    引擎不吃術語表時重翻也治不了違規，別浪費重翻預算。
    """
    from . import zh_tw  # 執行期取用，讓測試可 monkeypatch zh_tw 模組屬性

    issues: list[str] = []
    text = translation.strip()
    if zh_tw.contains_simplified(text):
        issues.append("simplified")
    if text == source.strip() and looks_untranslated(source):
        issues.append("untranslated")
    if display_width(text) > _MAX_WIDTH:
        issues.append("overlong")
    if (
        prev is not None
        and len(text) >= _MIN_SUSPECT_LEN
        and text == prev[1].strip()
        and source.strip() != prev[0].strip()
    ):
        issues.append("duplicate")
    if glossary and any(
        src in source and dst not in text for src, dst in glossary.items()
    ):
        issues.append("glossary")
    return issues
