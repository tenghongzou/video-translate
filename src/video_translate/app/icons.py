"""App 內的向量圖形：介面線性圖示集，以及 app icon 本身。

介面圖示（pixmap/icon）是自備的 SF Symbols 風格線稿——不依賴 SF Symbols
（Qt 取不到）也不依賴 qfluentwidgets：以 24×24 viewBox 的 SVG path 內嵌，
render 時代入顏色與尺寸，2x devicePixelRatio 輸出確保 Retina 銳利。

App icon（app_icon_pixmap）是另一回事：1024 viewBox、顏色寫死在圖形裡、
不套 DPR。它同時是打包用的 .icns/.ico 來源與 Dock 進度的底圖，兩邊必須
是同一張圖（見 app/dock.py 與 scripts/make_icon*.py）。
"""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray
from PySide6.QtGui import QIcon, QPixmap

# 24×24 viewBox 的圖示內容（stroke 用 {color} 佔位）
_PATHS: dict[str, str] = {
    # 影片（拖放區、系統匣）
    "film": (
        '<rect x="2" y="2" width="20" height="20" rx="2.5"/>'
        '<line x1="7" y1="2" x2="7" y2="22"/><line x1="17" y1="2" x2="17" y2="22"/>'
        '<line x1="2" y1="12" x2="22" y2="12"/>'
        '<line x1="2" y1="7" x2="7" y2="7"/><line x1="2" y1="17" x2="7" y2="17"/>'
        '<line x1="17" y1="7" x2="22" y2="7"/><line x1="17" y1="17" x2="22" y2="17"/>'
    ),
    # 設定齒輪（工具列）
    "gear": (
        '<circle cx="12" cy="12" r="3"/>'
        '<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1'
        " -2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1"
        " -2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06"
        "a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65"
        " 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65"
        " 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0"
        " 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65"
        " 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0"
        " 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2"
        ' 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/>'
    ),
    # 警告三角（banner）
    "warning": (
        '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0'
        ' 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>'
        '<line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>'
    ),
    # 關閉／取消
    "x": '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>',
    # 完成勾號（完成場景）
    "check": '<polyline points="20 6 9 17 4 12"/>',
    # 播放（完成列開啟影片）
    "play": '<polygon points="6 4 20 12 6 20 6 4"/>',
    # 字幕預覽（文件與文字行）
    "doc": (
        '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0'
        ' 2-2V8z"/><polyline points="14 2 14 8 20 8"/>'
        '<line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/>'
    ),
    # 移除（垃圾桶）
    "trash": (
        '<polyline points="3 6 5 6 21 6"/>'
        '<path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1'
        ' 2-2h4a2 2 0 0 1 2 2v2"/>'
        '<line x1="10" y1="11" x2="10" y2="17"/><line x1="14" y1="11" x2="14" y2="17"/>'
    ),
    # 重試（順時針箭頭）
    "retry": (
        '<polyline points="23 4 23 10 17 10"/>'
        '<path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>'
    ),
    # 在資料夾顯示
    "folder": (
        '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0'
        ' 0 1 2 2z"/>'
    ),
}

_SVG_TEMPLATE = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}" viewBox="0 0 24 24" '
    'fill="none" stroke="{color}" stroke-width="1.8" stroke-linecap="round" '
    'stroke-linejoin="round">{body}</svg>'
)


@lru_cache(maxsize=128)
def pixmap(name: str, color: str, size: int, dpr: float = 2.0) -> QPixmap:
    """以指定顏色與邏輯尺寸 render 圖示（2x DPR，Retina 銳利）。

    lru_cache：佇列列每次進度刷新都會重設按鈕圖示，SVG decode 不便宜；
    (name, color, size, dpr) 組合有限（圖示 × 主題色），快取常駐無妨。
    """
    svg = _SVG_TEMPLATE.format(px=int(size * dpr), color=color, body=_PATHS[name])
    pm = QPixmap()
    pm.loadFromData(QByteArray(svg.encode("utf-8")), "SVG")
    pm.setDevicePixelRatio(dpr)
    return pm


@lru_cache(maxsize=128)
def icon(name: str, color: str, size: int = 20) -> QIcon:
    return QIcon(pixmap(name, color, size))


# ---- App icon（Dock／工作列／打包用的同一份來源）----

# 1024 viewBox；圓角方塊留 10% 邊距（macOS 慣例）。
# Big Sur 式圓角方塊、Azure 品牌漸層底、白色膠框圖形＋底部兩條字幕條——
# 「影片進、字幕出」一眼可讀。
# scripts/make_icon.py 產 .icns 時也讀這裡，Dock 上畫進度的底圖才會與
# 打包出來的 app icon 是同一張（兩份 SVG 會悄悄走鐘）。
_APP_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}" viewBox="0 0 1024 1024">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#87CEEB"/>
      <stop offset="1" stop-color="#0C7095"/>
    </linearGradient>
  </defs>
  <rect x="100" y="100" width="824" height="824" rx="185" fill="url(#bg)"/>
  <!-- 膠框：圓角外框＋左右齒孔線＋橫向分隔 -->
  <g fill="none" stroke="#FFFFFF" stroke-width="44" stroke-linecap="round">
    <rect x="268" y="248" width="488" height="360" rx="48"/>
    <line x1="388" y1="268" x2="388" y2="588"/>
    <line x1="636" y1="268" x2="636" y2="588"/>
    <line x1="288" y1="428" x2="736" y2="428"/>
  </g>
  <!-- 字幕條：一長一短，圓頭 -->
  <g fill="#FFFFFF">
    <rect x="268" y="672" width="488" height="52" rx="26"/>
    <rect x="356" y="764" width="312" height="52" rx="26"/>
  </g>
</svg>"""


@lru_cache(maxsize=8)
def app_icon_pixmap(size: int) -> QPixmap:
    """App icon 的 pixmap（1:1 邏輯像素，不套 DPR）。

    Dock 進度是把進度條畫在這張圖上（見 app/dock.py），所以這裡要的是
    實際像素尺寸而非邏輯尺寸——設了 DPR 會讓 QPainter 的座標對不上。
    """
    pm = QPixmap()
    ok = pm.loadFromData(
        QByteArray(_APP_ICON_SVG.format(px=size).encode("utf-8")), "SVG"
    )
    assert ok and not pm.isNull(), f"App icon SVG render 失敗（{size}px）"
    return pm
