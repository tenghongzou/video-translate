"""設計 token 單一來源：色彩（深淺雙套）、字階、間距、圓角與全 app QSS。

策略是「原生控件 + 最小 QSS」：macOS 上原生 Qt 控件（按鈕、下拉、
勾選框、對話框）本來就渲染系統樣式，不要蓋掉；QSS 只管視窗底色、
主要按鈕（primaryButton）與 icon 工具鈕。自訂繪製的元件（進度條、
狀態點、拖放區）在 paint 時讀 token，主題切換重繪即生效。

所有色值都經過 WCAG 對比驗證（見 tests/test_theme.py）：
文字色對 bg-surface 與 bg-window 皆 ≥ 4.5:1。

字階同理是唯一來源：app 層只能經 apply_type()／type_font() 取字級，
不得自己寫 setPointSize/font-size（守門見 tests/test_type_scale.py）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

# ---- 字階（六級；全 app 僅此六個字級）----


@dataclass(frozen=True)
class TypeStyle:
    """字階的一級：字級（pt）與字重。字體家族一律沿用系統字體。"""

    size: int
    weight: QFont.Weight


_SEMIBOLD = QFont.Weight.DemiBold
_REGULAR = QFont.Weight.Normal

TITLE = TypeStyle(20, _SEMIBOLD)  # 場景標題（歡迎／空投遞／完成）
HEADLINE = TypeStyle(13, _SEMIBOLD)  # 檔名等次級標題
BODY = TypeStyle(13, _REGULAR)  # 內文（＝ macOS 系統預設字級）
CALLOUT = TypeStyle(12, _SEMIBOLD)  # 需要一眼抓到的短標籤（狀態）
FOOTNOTE = TypeStyle(12, _REGULAR)  # 註解、階段文字、摘要
CAPTION = TypeStyle(11, _REGULAR)  # 最次級的附註

# OpenType 等寬數字（tabular figures）：各數字等寬，數值推進時版面不抖動。
# PySide6 ≥ 6.8 已鎖定（見 pyproject），QFont.setFeature 可用。
_TABULAR_FIGURES = QFont.Tag("tnum")


def type_font(style: TypeStyle, base: QFont | None = None, *, tabular: bool = False) -> QFont:
    """依字階產生 QFont；base 給定時沿用其字體家族等其餘屬性。

    tabular=True 套等寬數字——用於會逐格推進的數值（進度百分比、
    剩餘時間、批次 k/n），避免數字換位時整行左右晃動。
    """
    font = QFont(base) if base is not None else QFont()
    font.setPointSize(style.size)
    font.setWeight(style.weight)
    if tabular:
        font.setFeature(_TABULAR_FIGURES, 1)
    return font


def apply_type(widget: QWidget, style: TypeStyle, *, tabular: bool = False) -> None:
    """把字階套到元件上（沿用元件目前的字體家族）。"""
    widget.setFont(type_font(style, widget.font(), tabular=tabular))


# ---- 間距（4pt 網格）與圓角 ----

SPACING_XS = 4
SPACING_SM = 8
SPACING_MD = 12
SPACING_LG = 16
SPACING_XL = 20

RADIUS_CONTROL = 6
RADIUS_CARD = 10
RADIUS_DROPZONE = 14

# ---- 色彩 token（淺/深各一套；語意名 → 色值）----

_LIGHT: dict[str, str] = {
    "bg-window": "#F5F5F7",
    "bg-surface": "#FFFFFF",
    "bg-surface-hover": "#F0F0F2",
    "border-hairline": "rgba(0, 0, 0, 0.10)",
    "text-primary": "#1D1D1F",
    "text-secondary": "#595959",  # 7.0:1（白底）
    # 品牌色 Azure 天藍：使用者指定 #87CEEB 太淺無法在淺底當文字/填色
    # （對白僅 1.7:1），淺色模式用同色相（197°）加深的 Azure
    "accent": "#0C7095",  # 5.6:1（白底）
    "accent-hover": "#0A6284",
    "accent-pressed": "#085370",
    "accent-tint": "rgba(12, 112, 149, 0.10)",
    "accent-text": "#FFFFFF",  # 主色按鈕上的文字（5.6:1）
    # 狀態色：處理中直接用品牌色（縮成 藍/綠/紅/琥珀/灰 五色系統）
    "status-running": "#0C7095",
    "status-done": "#1E7B34",  # 5.3:1
    "status-error": "#C42B1C",  # 5.7:1
    "status-warning": "#916100",  # 4.9:1（cancelled 等警示）
    "status-queued": "#595959",
    "status-warning-tint": "rgba(145, 97, 0, 0.08)",
    "progress-track": "rgba(0, 0, 0, 0.10)",
}

_DARK: dict[str, str] = {
    "bg-window": "#1E1E20",
    "bg-surface": "#2A2A2D",
    "bg-surface-hover": "#323235",
    "border-hairline": "rgba(255, 255, 255, 0.12)",
    "text-primary": "#F5F5F7",
    "text-secondary": "#9E9E9E",  # 5.3:1（surface 底）
    "accent": "#87CEEB",  # 品牌色 Azure 原色；8.2:1（surface 底）
    "accent-hover": "#9FD8F0",
    "accent-pressed": "#6FBFE0",
    "accent-tint": "rgba(135, 206, 235, 0.14)",
    "accent-text": "#1D1D1F",  # 淺 accent 上用深字（9.7:1）
    "status-running": "#87CEEB",
    "status-done": "#63D471",  # 7.6:1
    "status-error": "#FF7369",  # 5.4:1
    "status-warning": "#E3B341",  # 7.4:1
    "status-queued": "#9E9E9E",
    "status-warning-tint": "rgba(227, 179, 65, 0.12)",
    "progress-track": "rgba(255, 255, 255, 0.12)",
}


def is_dark() -> bool:
    """目前是否深色模式（Qt 6.5+ styleHints；無 app 或未知時視為淺色）。"""
    app = QGuiApplication.instance()
    if app is None:
        return False
    return app.styleHints().colorScheme() == Qt.ColorScheme.Dark


def color(name: str) -> str:
    """依目前主題取 token 色值（未知名稱直接 KeyError，寫錯早點炸）。"""
    return (_DARK if is_dark() else _LIGHT)[name]


def qcolor(name: str) -> QColor:
    """依目前主題取 token 色值並轉成 QColor（含 rgba() 的 alpha）。

    自繪元件要的是 QColor 不是 CSS 字串；alpha 也得跟著 token 走，
    否則深淺兩套的濃度差（如 accent-tint 0.10／0.14）會在自繪處被抹平。
    """
    css = color(name)
    if css.startswith("#"):
        return QColor(css)
    parts = css.removeprefix("rgba(").removesuffix(")").split(",")
    r, g, b = (int(p.strip()) for p in parts[:3])
    return QColor(r, g, b, round(float(parts[3].strip()) * 255))


def themed_color(name: str, dark: bool) -> str:
    """指定深/淺主題取 token 色值——語意層（theme.py）建立
    兩套具名映射時用，不必掏 _LIGHT/_DARK 私有字典。"""
    return (_DARK if dark else _LIGHT)[name]


def subscribe_color_scheme(callback) -> None:  # noqa: ANN001
    """系統深淺色切換時回呼。

    callback 必須是 QObject 的 bound method——Qt 會在 receiver 銷毀時
    自動斷線；傳 lambda 會讓已銷毀元件繼續收事件。
    """
    app = QGuiApplication.instance()
    if app is None:
        return
    hints = app.styleHints()
    if hasattr(hints, "colorSchemeChanged"):
        hints.colorSchemeChanged.connect(callback)


def app_qss() -> str:
    """全 app QSS：視窗底色 + primaryButton + icon 工具鈕。

    刻意不碰原生控件（QPushButton 一般款、QComboBox、QCheckBox…）——
    macOS 原生渲染就是目標樣式，蓋了反而變假。
    """
    return f"""
QMainWindow, QDialog {{
    background: {color("bg-window")};
}}
QPushButton#primaryButton {{
    background: {color("accent")};
    color: {color("accent-text")};
    border: none;
    border-radius: {RADIUS_CONTROL}px;
    padding: 5px 14px;
    font-weight: {_SEMIBOLD.value};
}}
QPushButton#primaryButton:hover {{
    background: {color("accent-hover")};
}}
QPushButton#primaryButton:pressed {{
    background: {color("accent-pressed")};
}}
QPushButton#primaryButton:disabled {{
    background: {color("accent-tint")};
    color: {color("text-secondary")};
}}
QPushButton#primaryButton:focus {{
    border: 2px solid palette(highlight);
    padding: 3px 12px;
}}
QToolButton {{
    border: none;
    border-radius: {RADIUS_CONTROL}px;
    padding: 4px;
    background: transparent;
}}
QToolButton:hover {{
    background: {color("accent-tint")};
}}
QToolButton:pressed {{
    background: {color("accent-tint")};
}}
QToolButton:focus {{
    border: 2px solid palette(highlight);
    padding: 2px;
}}
"""
