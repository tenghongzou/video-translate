"""QApplication 進入點。"""

from __future__ import annotations

import sys

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication
from qfluentwidgets import Theme, setTheme, setThemeColor

from video_translate.app.main_window import MainWindow


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("VideoTranslate")
    app.setOrganizationName("VideoTranslate")
    setTheme(Theme.AUTO)
    setThemeColor(QColor("#7C5CFC"))  # 品牌主色

    # 運行中切換系統外觀時 qfluentwidgets 不會自動跟進（Qt 6.5+ 才有此 signal），
    # 監聽系統色彩配置變化後重套 AUTO 主題讓深/淺色即時切換。
    style_hints = app.styleHints()
    if hasattr(style_hints, "colorSchemeChanged"):
        style_hints.colorSchemeChanged.connect(lambda _scheme: setTheme(Theme.AUTO))

    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
