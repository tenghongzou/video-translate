"""語意樣式層：狀態色、佇列卡片 QSS、次要文字色（色值來源見 tokens.py）。"""

from __future__ import annotations

from video_translate.app import tokens

# 各狀態對應的顯示顏色——淺色主題（值同步自 tokens._LIGHT，這裡保留
# 具名字典是為了測試與「未知狀態回灰」的語意映射）
STATUS_COLORS_LIGHT: dict[str, str] = {
    "queued": tokens._LIGHT["status-queued"],
    "running": tokens._LIGHT["status-running"],
    "done": tokens._LIGHT["status-done"],
    "error": tokens._LIGHT["status-error"],
    "cancelled": tokens._LIGHT["status-warning"],
}

# 各狀態對應的顯示顏色——深色主題
STATUS_COLORS_DARK: dict[str, str] = {
    "queued": tokens._DARK["status-queued"],
    "running": tokens._DARK["status-running"],
    "done": tokens._DARK["status-done"],
    "error": tokens._DARK["status-error"],
    "cancelled": tokens._DARK["status-warning"],
}

# 向後相容：既有程式仍讀 theme.STATUS_COLORS（＝淺色那套）。
# 新程式請改用 status_color()，會依目前主題自動挑色。
STATUS_COLORS: dict[str, str] = STATUS_COLORS_LIGHT


def status_color(status: str) -> str:
    """依目前主題回傳狀態色（未知狀態回灰）。"""
    palette = STATUS_COLORS_DARK if tokens.is_dark() else STATUS_COLORS_LIGHT
    return palette.get(status, palette["queued"])


def surface_card_qss(object_name: str) -> str:
    """卡片容器的基礎 QSS：surface 底、hairline 邊框、card 圓角。"""
    return f"""
QFrame#{object_name} {{
    background: {tokens.color("bg-surface")};
    border: 1px solid {tokens.color("border-hairline")};
    border-radius: {tokens.RADIUS_CARD}px;
}}
"""


def job_row_qss(status: str) -> str:
    """依狀態回傳卡片 QSS：error/done 帶 3px 左側色條與微染背景。"""
    tint = _row_tint(status)
    if tint is None:
        return surface_card_qss("jobRow")
    return f"""
QFrame#jobRow {{
    background: {tint};
    border: 1px solid {tokens.color("border-hairline")};
    border-left: 3px solid {status_color(status)};
    border-radius: {tokens.RADIUS_CARD}px;
}}
"""


def _row_tint(status: str) -> str | None:
    """error/done 卡片的微染背景（淺色 5%、深色 8%，由狀態色算出）。"""
    if status not in ("error", "done"):
        return None
    color = status_color(status)
    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    alpha = 0.08 if tokens.is_dark() else 0.05
    return f"rgba({r}, {g}, {b}, {alpha})"


def secondary_text_color() -> str:
    """次要文字灰：依主題挑達 WCAG 4.5:1 對比的灰階（淺 7.0:1／深 5.3:1）。"""
    return tokens.color("text-secondary")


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
