"""繁體中文保證層：OpenCC 轉換與簡體字偵測。"""

from __future__ import annotations

from opencc import OpenCC

# 模組層級建立轉換器（初始化需載入字典，只做一次）
_s2twp = OpenCC("s2twp")
_s2t = OpenCC("s2t")


def to_zh_tw(text: str) -> str:
    """簡體（或混雜）文字 → 台灣繁體含台灣用語；對已是繁體的文字近似恆等。"""
    return _s2twp.convert(text)


def contains_simplified(text: str) -> bool:
    """是否含簡體字：s2t 轉換後有變化即判定。

    純繁體、日文（含日文漢字如「変換」）、英文皆回傳 False——
    日文新字體不在 OpenCC 簡→繁字典中，不會被誤轉。
    """
    return _s2t.convert(text) != text


def fix_line(text: str) -> str:
    """單行修正入口（目前等同 to_zh_tw，保留給未來擴充）。"""
    return to_zh_tw(text)
