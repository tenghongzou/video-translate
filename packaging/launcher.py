"""PyInstaller 進入點。

`VideoTranslate --self-check`：不啟動 GUI，僅驗證打包後關鍵相依可正常
import（opencc 字典、faster-whisper、ctranslate2、PySide6/qfluentwidgets、
PyAV），成功印出 OK 後退出——作為打包產物的永久診斷功能。
"""

from __future__ import annotations

import sys


def _self_check() -> int:
    failures: list[str] = []

    def check(name: str, fn) -> None:
        try:
            detail = fn()
        except Exception as exc:  # noqa: BLE001 - 診斷用途，需捕捉一切
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
            print(f"FAIL {name}: {exc}")
        else:
            print(f"OK   {name}" + (f" ({detail})" if detail else ""))

    def _opencc() -> str:
        from opencc import OpenCC

        # 建構子會載入字典 JSON；轉換結果驗證字典真的可用
        result = OpenCC("s2twp").convert("软件内存")
        assert result == "軟體記憶體", result
        return f"s2twp: 软件内存 -> {result}"

    def _faster_whisper() -> str:
        import faster_whisper
        from faster_whisper import WhisperModel  # noqa: F401

        return f"version {faster_whisper.__version__}"

    def _ctranslate2() -> str:
        import ctranslate2

        return f"version {ctranslate2.__version__}"

    def _qt() -> str:
        import PySide6.QtCore
        import qfluentwidgets  # noqa: F401

        return f"Qt {PySide6.QtCore.qVersion()}"

    def _av() -> str:
        import av

        return f"version {av.__version__}"

    check("opencc", _opencc)
    check("faster_whisper", _faster_whisper)
    check("ctranslate2", _ctranslate2)
    check("PySide6/qfluentwidgets", _qt)
    check("av", _av)

    if failures:
        print(f"self-check FAILED ({len(failures)} error(s))")
        return 1
    print("self-check OK")
    return 0


if __name__ == "__main__":
    if "--self-check" in sys.argv[1:]:
        sys.exit(_self_check())

    from video_translate.app.main import main

    main()
