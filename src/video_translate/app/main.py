"""QApplication 進入點。"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from video_translate.app import tokens
from video_translate.app.main_window import MainWindow


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("VideoTranslate")
    app.setOrganizationName("VideoTranslate")
    app.setStyleSheet(tokens.app_qss())

    # 運行中切換系統外觀：重套依主題產生的 QSS（Qt 6.5+ 才有此 signal）。
    # 各自訂繪製元件在 paint 時讀 token，只需重繪，由各元件自行訂閱。
    style_hints = app.styleHints()
    if hasattr(style_hints, "colorSchemeChanged"):
        style_hints.colorSchemeChanged.connect(
            lambda _scheme: app.setStyleSheet(tokens.app_qss())
        )

    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
