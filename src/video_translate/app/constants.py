"""app 層共用常數（拆自 main_window，讓 dialogs 等模組免循環匯入）。"""

from __future__ import annotations

WINDOW_TITLE = "影片自動字幕翻譯"

# (內部值, 顯示文字)
LANG_OPTIONS: list[tuple[str, str]] = [
    ("auto", "自動偵測"),
    ("ja", "日文"),
    ("en", "英文"),
    ("zh", "中文（不翻譯，僅轉繁中）"),
]
