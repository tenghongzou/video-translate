# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec：macOS VideoTranslate.app（onedir + windowed）。

建置：scripts/build_macos.sh（等同
`.venv/bin/pyinstaller packaging/VideoTranslate.spec --noconfirm`）。

關鍵決策：
- opencc 字典 JSON、faster_whisper VAD assets 用 collect_data_files 收齊，
  漏掉會在執行期（OpenCC 初始化 / VAD 啟用）直接炸。
- qfluentwidgets 1.11.x 的 qss/圖示已編進 `_rc/resource.py`（Qt 資源模組），
  collect_data_files 目前回傳空集合，仍保留呼叫以相容未來改回鬆散檔案的版本。
- ctranslate2 的 libctranslate2 dylib 用 collect_dynamic_libs 收。
- ffmpeg 不打包：執行期偵測 PATH，程式內已有安裝引導訊息。
- PySide6 只留 App 與 qfluentwidgets 真正用到的模組（qfluentwidgets 需要
  QtSvg/QtXml，不可排除）；QtWebEngine/Qt3D/QtQuick 等大型模組全排除瘦身。
"""

import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

SPEC_DIR = Path(SPECPATH).resolve()  # noqa: F821 - SPECPATH 由 PyInstaller 注入
PROJECT_ROOT = SPEC_DIR.parent

# 版本以 pyproject.toml 為唯一來源（目前 0.1.0）
with open(PROJECT_ROOT / "pyproject.toml", "rb") as f:
    APP_VERSION = tomllib.load(f)["project"]["version"]

datas = (
    # opencc-python-reimplemented 的 config/*.json 與 dictionary/*.txt
    collect_data_files("opencc")
    # qfluentwidgets 資源（1.11.x 為空，見上方說明）
    + collect_data_files("qfluentwidgets")
    # faster_whisper/assets/silero_vad_*.onnx
    + collect_data_files("faster_whisper")
)

binaries = collect_dynamic_libs("ctranslate2")

hiddenimports = [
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
    # qfluentwidgets.multimedia 未被本 App import，top-level 也不會載入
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
    icon=None,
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
