# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec：macOS VideoTranslate.app（onedir + windowed）。

建置：scripts/build_macos.sh（等同
`.venv/bin/pyinstaller packaging/VideoTranslate.spec --noconfirm`）。

關鍵決策：
- opencc 字典 JSON、faster_whisper VAD assets 用 collect_data_files 收齊，
  漏掉會在執行期（OpenCC 初始化 / VAD 啟用）直接炸。
- ctranslate2 的 libctranslate2 dylib 用 collect_dynamic_libs 收。
- llama-cpp-python（內置翻譯引擎 embedded 用）：libllama/libggml 系 dylib 在
  llama_cpp/lib/ 下，用 collect_dynamic_libs 收；collect_data_files 另收
  py.typed（本版無鬆散 .metal shader，Metal 後端已編進 libggml-metal.dylib，
  若未來版本改回鬆散資源檔也一併涵蓋）。GGUF 模型不打包，首次使用下載。
- ffmpeg 隨包（martin-riedl.de arm64 靜態版，GPL，含 libass）：
  scripts/fetch_ffmpeg.py 先下載到 packaging/vendor/，spec 以 binaries 收入
  （目的地 '.' → Contents/Frameworks，PyInstaller 6+ 的 sys._MEIPASS 指向該處，
  core/audio.py 凍結時優先用它）。授權文本 packaging/licenses/ 一併收進。
  將來上 Developer ID 簽章時，binaries 內的 Mach-O 會被 PyInstaller 自動重簽。
  研究依據見 docs/ffmpeg-bundling-research.md。
- PySide6 只留 App 真正用到的模組；QtWebEngine/Qt3D/QtQuick 等大型模組
  全排除瘦身。**QtSvg 與 imageformats/libqsvg plugin 不可排除**——App 圖示
  以 SVG render（video_translate.app.icons），排掉會全部變空白。
"""

import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

SPEC_DIR = Path(SPECPATH).resolve()  # noqa: F821 - SPECPATH 由 PyInstaller 注入
PROJECT_ROOT = SPEC_DIR.parent

# 版本以 pyproject.toml 為唯一來源（目前 1.0.0）
with open(PROJECT_ROOT / "pyproject.toml", "rb") as f:
    APP_VERSION = tomllib.load(f)["project"]["version"]

datas = (
    # opencc-python-reimplemented 的 config/*.json 與 dictionary/*.txt
    collect_data_files("opencc")
    # faster_whisper/assets/silero_vad_*.onnx
    + collect_data_files("faster_whisper")
    # llama_cpp 的 py.typed 與未來可能的 .metal shader 資源檔
    # （lib/ 下的 dylib 也會被抓進來，與下方 collect_dynamic_libs 重複無妨，
    #  PyInstaller 會依目的路徑去重）
    + collect_data_files("llama_cpp")
)

binaries = (
    collect_dynamic_libs("ctranslate2")
    # llama-cpp-python 的 libllama/libggml 系 dylib（llama_cpp/lib/）
    + collect_dynamic_libs("llama_cpp")
)

# 隨包 ffmpeg：fetch_ffmpeg.py 下載釘選版本並驗 SHA256；漏跑就直接擋下建置。
# 注意 vendor 版為 arm64-only，與「產物架構跟隨建置機器（Apple Silicon）」一致。
_VENDOR_FFMPEG = PROJECT_ROOT / "packaging" / "vendor" / "macos-arm64" / "ffmpeg"
if not _VENDOR_FFMPEG.exists():
    raise SystemExit(
        "缺 packaging/vendor/macos-arm64/ffmpeg —— 先執行 "
        "`.venv/bin/python scripts/fetch_ffmpeg.py --platform macos`"
    )
binaries += [(str(_VENDOR_FFMPEG), ".")]

# ffmpeg（GPL）授權全文與第三方聲明，隨產物散布是 GPL 的散布義務
datas += [(str(PROJECT_ROOT / "packaging" / "licenses"), "licenses")]
# 本專案授權（Apache-2.0）、NOTICE 與使用條款
datas += [(str(PROJECT_ROOT / n), "licenses") for n in ("LICENSE", "NOTICE", "TERMS.md")]

hiddenimports = [
    # App 圖示以 SVG render：QtSvg 沒被任何模組顯式 import（QPixmap 走
    # imageformat plugin），不明列 PyInstaller 就不收 libqsvg → 圖示全空白
    "PySide6.QtSvg",
    # core/asr.py 內 lazy import，保險起見明列
    "faster_whisper",
    "ctranslate2",
    # faster-whisper 的執行期相依（av 有 hooks-contrib hook，明列觸發之）
    "av",
    "onnxruntime",
    "tokenizers",
    "huggingface_hub",
    # keyring 後端以 entry point 載入，靜態分析抓不到
    "keyring.backends.macOS",
    # asr.py lazy import
    "platformdirs",
    # 內置翻譯引擎（embedded）：llama-cpp-python 為 lazy import，
    # diskcache/jinja2 是它的執行期相依
    "llama_cpp",
    "diskcache",
    "jinja2",
]

excludes = [
    # --- PySide6 瘦身：App + qfluentwidgets 用不到的大模組 ---
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtWebView",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DExtras",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuickWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtSpatialAudio",
    "PySide6.QtTextToSpeech",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtLocation",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSerialBus",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtUiTools",
    "PySide6.QtHttpServer",
    "PySide6.QtNetworkAuth",
    # --- 連帶收進來也不需要的 ---
    "matplotlib",
    "tkinter",
    "IPython",
    "pytest",
]

a = Analysis(
    [str(SPEC_DIR / "launcher.py")],
    pathex=[str(PROJECT_ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

# Qt plugin 連帶收進的大型 framework 再修剪：
# - platforminputcontexts/libqtvirtualkeyboardplugin → 拖進 QtVirtualKeyboard/QtQml/QtQuick
# - imageformats/libqpdf → 拖進 QtPdf
# 純 QtWidgets App 不需要這些，移除 plugin 與對應 framework（約省 20MB）。
_QT_PRUNE_PATTERNS = (
    "PySide6/Qt/lib/QtPdf.",
    "PySide6/Qt/lib/QtQml",
    "PySide6/Qt/lib/QtQuick",
    "PySide6/Qt/lib/QtVirtualKeyboard",
    "PySide6/Qt/plugins/platforminputcontexts/libqtvirtualkeyboardplugin",
    "PySide6/Qt/plugins/imageformats/libqpdf",
)


def _prune_qt(toc):
    return [entry for entry in toc if not any(p in entry[0] for p in _QT_PRUNE_PATTERNS)]


a.binaries = _prune_qt(a.binaries)
a.datas = _prune_qt(a.datas)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VideoTranslate",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # windowed；直接執行 Contents/MacOS/VideoTranslate 仍可看 stdout/stderr
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,  # 依建置機器（Apple Silicon → arm64）
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="VideoTranslate",
)

app = BUNDLE(
    coll,
    name="VideoTranslate.app",
    # scripts/make_icon.py 產生（膠框＋字幕條、Azure 品牌漸層）
    icon=str(SPEC_DIR / "VideoTranslate.icns"),
    bundle_identifier="com.tenghongzou.videotranslate",
    version=APP_VERSION,
    info_plist={
        "CFBundleName": "VideoTranslate",
        "CFBundleDisplayName": "VideoTranslate",
        "CFBundleShortVersionString": APP_VERSION,
        "CFBundleVersion": APP_VERSION,
        "NSHighResolutionCapable": True,
        # 允許把影片檔拖到 Dock 圖示（PLAN 10.4）
        "CFBundleDocumentTypes": [
            {
                "CFBundleTypeName": "Video File",
                "CFBundleTypeRole": "Viewer",
                "LSHandlerRank": "Alternate",
                "LSItemContentTypes": ["public.movie"],
            }
        ],
    },
)
