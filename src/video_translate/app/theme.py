"""集中少量樣式常數與 QSS 微調（狀態色依主題雙套配置）。"""

from __future__ import annotations

# 各狀態對應的顯示顏色——淺色主題（深底不適用，見 STATUS_COLORS_DARK）
STATUS_COLORS_LIGHT: dict[str, str] = {
    "queued": "#6e6e6e",
    "running": "#005FB8",
    "done": "#0F7B0F",
    "error": "#C42B1C",
    "cancelled": "#9D5D00",
}

# 各狀態對應的顯示顏色——深色主題（提高亮度以達對比標準）
STATUS_COLORS_DARK: dict[str, str] = {
    "queued": "#9E9E9E",
    "running": "#60CDFF",
    "done": "#6CCB5F",
    "error": "#FF99A4",
    "cancelled": "#FCE100",
}

# 向後相容：既有程式仍讀 theme.STATUS_COLORS（＝淺色那套）。
# 新程式請改用 status_color()，會依目前主題自動挑色。
STATUS_COLORS: dict[str, str] = STATUS_COLORS_LIGHT


def status_color(status: str) -> str:
    """依目前主題回傳狀態色（未知狀態回灰）。"""
    from qfluentwidgets import isDarkTheme

    palette = STATUS_COLORS_DARK if isDarkTheme() else STATUS_COLORS_LIGHT
    return palette.get(status, palette["queued"])


# 工作列卡片的輕量 QSS（一般狀態）
JOB_ROW_QSS = """
QFrame#jobRow {
    background: palette(base);
    border: 1px solid palette(midlight);
    border-radius: 8px;
}
"""

# error/done 卡片的微染背景（淺色 5%、深色 8%，配合亮色系狀態色）
_ROW_TINTS_LIGHT: dict[str, str] = {
    "error": "rgba(196, 43, 28, 0.05)",
    "done": "rgba(15, 123, 15, 0.05)",
}
_ROW_TINTS_DARK: dict[str, str] = {
    "error": "rgba(255, 153, 164, 0.08)",
    "done": "rgba(108, 203, 95, 0.08)",
}


def job_row_qss(status: str) -> str:
    """依狀態回傳卡片 QSS：error/done 帶 3px 左側色條與微染背景，其餘同 JOB_ROW_QSS。"""
    from qfluentwidgets import isDarkTheme

    tints = _ROW_TINTS_DARK if isDarkTheme() else _ROW_TINTS_LIGHT
    tint = tints.get(status)
    if tint is None:
        return JOB_ROW_QSS
    # 基底沿用 JOB_ROW_QSS 的圓角/邊框，僅替換背景並加左側狀態色條
    return f"""
QFrame#jobRow {{
    background: {tint};
    border: 1px solid palette(midlight);
    border-left: 3px solid {status_color(status)};
    border-radius: 8px;
}}
"""


def secondary_text_color() -> str:
    """次要文字灰：依主題挑達 WCAG 4.5:1 對比的灰階（淺 7.0:1／深 6.2:1）。"""
    from qfluentwidgets import isDarkTheme

    return "#9E9E9E" if isDarkTheme() else "#595959"


def detail_text_color(status: str) -> str:
    """卡片次要文字（階段/錯誤詳情）用色：error 用狀態錯誤色，其餘用達標次要灰。"""
    if status == "error":
        return status_color("error")
    return secondary_text_color()


def ensure_keyboard_focus(*widgets) -> None:  # noqa: ANN002
    """互動元件明確設 StrongFocus。

    macOS 系統「鍵盤導覽」關閉（預設）時，原生樣式會讓 Tab 跳過按鈕類元件；
    明確宣告 StrongFocus 才能保證純鍵盤可達（WCAG 2.1.1）。
    """
    from PySide6.QtCore import Qt

    for widget in widgets:
        widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
