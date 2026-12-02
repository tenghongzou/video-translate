"""PyInstaller 進入點。

`VideoTranslate --self-check`：不啟動 GUI，僅驗證打包後關鍵相依可正常
import（opencc 字典、faster-whisper、ctranslate2、PySide6 與 SVG 圖示
render、PyAV、隨包 ffmpeg 的定位與 subtitles filter），成功印出 OK 後
退出——作為打包產物的永久診斷功能。

`VideoTranslate --cli <args...>`：走 CLI 進入點跑完整 pipeline，
不開 GUI——可在終端機直接測試打包產物的字幕流程。
"""

from __future__ import annotations

import multiprocessing
import sys


def _force_utf8_streams() -> None:
    """把 stdout/stderr 轉成 UTF-8（errors="replace"）。

    Windows 繁中 locale 的主控台是 cp950，--self-check / --cli 會 print 中文
    （opencc 轉換結果、pipeline 進度），直接寫 cp950 會 UnicodeEncodeError 崩潰。
    凍結後的 windowed 產物 stdout 可能為 None，故逐一防呆。macOS 上 stream 本就
    UTF-8，reconfigure 無害。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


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
        from PySide6.QtGui import QGuiApplication

        # App 圖示以 SVG render（video_translate.app.icons），
        # 驗證 imageformats/libqsvg plugin 有被打進 bundle
        app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
        from video_translate.app import icons

        assert not icons.pixmap("film", "#000000", 16).isNull(), "SVG plugin 缺失"
        return f"Qt {PySide6.QtCore.qVersion()}"

    def _av() -> str:
        import av

        return f"version {av.__version__}"

    def _ffmpeg() -> str:
        # 驗證隨包 ffmpeg 可被定位（sys._MEIPASS）且具 subtitles filter（libass）
        from video_translate.core.audio import _bundled_ffmpeg
        from video_translate.core.burn import find_burn_ffmpeg

        path = find_burn_ffmpeg()
        origin = "bundled" if path == _bundled_ffmpeg() else "PATH"
        return f"{origin}: {path}"

    def _gpu_accel() -> str:
        # 只回報狀態、不視為失敗：沒有 NVIDIA GPU 時內置引擎本就走 CPU
        from video_translate.core import gpu_runtime, llama_server  # noqa: F401

        if not gpu_runtime.is_supported_platform():
            return "不支援此平台（內置引擎走 CPU）"
        if not gpu_runtime.has_nvidia_gpu():
            return "未偵測到 NVIDIA GPU（內置引擎走 CPU）"
        if not gpu_runtime.has_runtime():
            return "偵測到 NVIDIA GPU，加速元件尚未下載"
        return f"就緒：{gpu_runtime.server_exe()}"

    check("opencc", _opencc)
    check("faster_whisper", _faster_whisper)
    check("ctranslate2", _ctranslate2)
    check("PySide6/SVG icons", _qt)
    check("av", _av)
    check("ffmpeg (burn)", _ffmpeg)
    check("GPU 加速 (llama-server)", _gpu_accel)

    if failures:
        print(f"self-check FAILED ({len(failures)} error(s))")
        return 1
    print("self-check OK")
    return 0


if __name__ == "__main__":
    # 凍結後相依若 spawn 子行程，子行程會重新執行本進入點——
    # 沒有這行就會多開一個 GUI 視窗並互等卡死
    multiprocessing.freeze_support()

    _force_utf8_streams()

    if "--self-check" in sys.argv[1:]:
        sys.exit(_self_check())

    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        from video_translate.__main__ import main as cli_main

        sys.argv = [sys.argv[0], *sys.argv[2:]]
        cli_main()
        sys.exit(0)

    from video_translate.app.main import main

    main()
