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

## 首次使用時下載的元件（不隨包散布）

以下元件不含在安裝檔內，由使用者的電腦首次使用時直接向原發布者下載，適用各自條款：

- **Whisper large-v3**（Systran/faster-whisper-large-v3，Hugging Face）：MIT。
- **Tencent Hunyuan-MT-7B**（mradermacher/Hunyuan-MT-7B-GGUF，Hugging Face）：
  Tencent Hunyuan Community License Agreement（不適用於歐盟、英國、南韓；
  使用限制見 `TERMS.md`）。
  Tencent Hunyuan is licensed under the Tencent Hunyuan Community License Agreement,
  Copyright © 2025 Tencent. All Rights Reserved. The trademark rights of
  "Tencent Hunyuan" are owned by Tencent or its affiliate.
- **llama.cpp `llama-server` CUDA build**（ggml-org/llama.cpp GitHub Releases）：MIT；
  其附帶的 CUDA runtime DLL 依 NVIDIA CUDA Toolkit EULA 之可再散布條款。

## 本專案

VideoTranslate 本身依 Apache License 2.0 授權（`LICENSE`、`NOTICE`）。

## 其他

其餘 Python 相依（PySide6/Qt、faster-whisper、ctranslate2、onnxruntime、
llama-cpp-python、OpenCC 等）之授權由各套件於安裝目錄自帶的
dist-info/licenses 檔案聲明。
