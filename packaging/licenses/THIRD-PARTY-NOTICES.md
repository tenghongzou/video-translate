# 第三方元件授權聲明

本目錄隨打包產物散布（`licenses/`），對應 GPL/LGPL 的散布義務。
研究與決策依據：`docs/ffmpeg-bundling-research.md`。

## FFmpeg（隨包執行檔）

本 App 隨附一支未經修改的 FFmpeg 執行檔，僅供「燒錄字幕」功能以獨立行程呼叫：

- **Windows**：FFmpeg 8.1.2 essentials build by Gyan Doshi（https://www.gyan.dev/ffmpeg/builds/），
  GPLv3 授權，含 libass（字幕渲染）與 libx264（H.264 編碼）。
- **macOS (arm64)**：FFmpeg 8.1.2 static build by Martin Riedl（https://ffmpeg.martin-riedl.de/），
  GPL 授權，含 libass 與 x264/x265。建置腳本：https://git.martin-riedl.de/ffmpeg/build-script

授權全文見同目錄 `ffmpeg-GPL-3.0.txt`。FFmpeg 是 FFmpeg 團隊的商標，
版權屬其貢獻者所有（https://ffmpeg.org/legal.html）。

**對應原始碼**：本 App 未修改 FFmpeg。上述版本的完整原始碼：

- FFmpeg 8.1.2：https://ffmpeg.org/releases/ffmpeg-8.1.2.tar.xz
- 各 build 的組態（configure 旗標）可執行 `ffmpeg -buildconf` 查看；
  第三方庫原始碼由各 build 提供者頁面連結（gyan.dev / martin-riedl.de）。

## PyAV 內嵌 FFmpeg 函式庫

本 App 透過 Python 套件 PyAV（BSD-3 授權）內嵌 FFmpeg 8.x 的共享函式庫
（libavcodec 等，LGPL v3），其中亦包含 GPL v2 授權的 libx264 與 libx265
編碼器函式庫。各元件授權全文見安裝目錄內 PyAV 套件自帶的授權檔，
原始碼：https://github.com/PyAV-Org/pyav-ffmpeg （FFmpeg 建置腳本與版本釘選）、
https://code.videolan.org/videolan/x264 、https://bitbucket.org/multicoreware/x265_git 。

## 其他

其餘 Python 相依（PySide6/Qt、faster-whisper、ctranslate2、onnxruntime、
llama-cpp-python、OpenCC 等）之授權由各套件於安裝目錄自帶的
dist-info/licenses 檔案聲明。
