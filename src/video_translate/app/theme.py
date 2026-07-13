"""集中少量樣式常數與 QSS 微調。"""

from __future__ import annotations

# 各狀態對應的顯示顏色（列狀態文字用）
STATUS_COLORS: dict[str, str] = {
    "queued": "#8a8a8a",
    "running": "#0078d4",
    "done": "#107c10",
    "error": "#c42b1c",
    "cancelled": "#8a6d00",
}

# 工作列卡片的輕量 QSS
JOB_ROW_QSS = """
QFrame#jobRow {
    background: palette(base);
    border: 1px solid palette(midlight);
    border-radius: 8px;
}
"""
