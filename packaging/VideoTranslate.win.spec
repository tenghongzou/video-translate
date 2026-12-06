# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec：Windows VideoTranslate（onedir + windowed）。

建置：scripts/build_windows.ps1（等同
`.venv\\Scripts\\pyinstaller packaging/VideoTranslate.win.spec --noconfirm`）。
產出 dist/VideoTranslate/VideoTranslate.exe（onedir）。

與 macOS spec（VideoTranslate.spec）的差異：
- 無 BUNDLE（macOS 專屬）；Windows onedir 直接以 EXE + COLLECT 產出資料夾。
- keyring 後端改 keyring.backends.Windows（Credential Locker），非 macOS。
- 圖示用 .ico（scripts/make_icon_win.py 產）而非 .icns。
- Qt 修剪的路徑用 Windows 佈局（Qt DLL 在 PySide6/Qt/bin，非 lib；
  DLL 命名 Qt6Qml.dll 等），比對時把路徑分隔統一成 '/'。

共用決策（同 macOS spec）：
- opencc 字典 JSON、faster_whisper VAD assets 用 collect_data_files 收齊。
- ctranslate2 / llama_cpp 的原生 DLL 用 collect_dynamic_libs 收。
- ffmpeg 隨包（gyan.dev essentials，GPLv3，含 libass+libx264）：
  scripts/fetch_ffmpeg.py 先下載到 packaging/vendor/，spec 以 binaries 收入
  _internal 根；執行期由 core/audio.py 用 sys._MEIPASS 定位（凍結時優先於
  PATH）。授權文本 packaging/licenses/ 一併收進 licenses/。
  研究依據見 docs/ffmpeg-bundling-research.md。
- GGUF / whisper 模型不打包，首次下載。
- QtSvg 與 imageformats/qsvg plugin 不可排除——App 圖示以 SVG render。
"""

import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

SPEC_DIR = Path(SPECPATH).resolve()  # noqa: F821 - SPECPATH 由 PyInstaller 注入
PROJECT_ROOT = SPEC_DIR.parent

with open(PROJECT_ROOT / "pyproject.toml", "rb") as f:
    APP_VERSION = tomllib.load(f)["project"]["version"]

datas = (
    collect_data_files("opencc")
    + collect_data_files("faster_whisper")
    + collect_data_files("llama_cpp")
)

binaries = (
    collect_dynamic_libs("ctranslate2")
    + collect_dynamic_libs("llama_cpp")
)

# 隨包 ffmpeg：fetch_ffmpeg.py 下載釘選版本並驗 SHA256；漏跑就直接擋下建置
_VENDOR_FFMPEG = PROJECT_ROOT / "packaging" / "vendor" / "windows-x64" / "ffmpeg.exe"
if not _VENDOR_FFMPEG.exists():
    raise SystemExit(
        "缺 packaging/vendor/windows-x64/ffmpeg.exe —— 先執行 "
        "`.venv\\Scripts\\python scripts/fetch_ffmpeg.py --platform windows`"
    )
binaries += [(str(_VENDOR_FFMPEG), ".")]

# ffmpeg（GPLv3）授權全文與第三方聲明，隨產物散布是 GPL 的散布義務
datas += [(str(PROJECT_ROOT / "packaging" / "licenses"), "licenses")]
# 本專案授權（Apache-2.0）、NOTICE 與使用條款
datas += [(str(PROJECT_ROOT / n), "licenses") for n in ("LICENSE", "NOTICE", "TERMS.md")]

hiddenimports = [
    "PySide6.QtSvg",
    "faster_whisper",
    "ctranslate2",
    "av",
    "onnxruntime",
    "tokenizers",
    "huggingface_hub",
    # keyring 後端以 entry point 載入，靜態分析抓不到（Windows Credential Locker）
    "keyring.backends.Windows",
    "platformdirs",
    "llama_cpp",
    "diskcache",
    "jinja2",
]

excludes = [
    # --- PySide6 瘦身：App 用不到的大模組 ---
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

# Qt plugin 連帶收進的大型 DLL 再修剪（Windows 佈局：DLL 在 PySide6/Qt/bin，
# 命名如 Qt6Qml.dll；plugin 在 PySide6/Qt/plugins）。比對前把分隔統一成 '/'。
_QT_PRUNE_PATTERNS = (
    "PySide6/Qt/bin/Qt6Pdf.dll",
    "PySide6/Qt/bin/Qt6Qml",
    "PySide6/Qt/bin/Qt6Quick",
    "PySide6/Qt/bin/Qt6VirtualKeyboard",
    "PySide6/Qt/plugins/platforminputcontexts/qtvirtualkeyboardplugin",
    "PySide6/Qt/plugins/imageformats/qpdf",
)


def _prune_qt(toc):
    def keep(entry):
        dest = entry[0].replace("\\", "/")
        return not any(p in dest for p in _QT_PRUNE_PATTERNS)

    return [entry for entry in toc if keep(entry)]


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
    console=False,  # windowed（GUI）；診斷改用 --self-check
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(SPEC_DIR / "VideoTranslate.ico"),
    version=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="VideoTranslate",
)
