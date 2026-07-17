"""下載釘選版本的 ffmpeg 到 packaging/vendor/，供 PyInstaller 隨包。

用法：.venv 的 python 執行 `python scripts/fetch_ffmpeg.py [--platform windows|macos] [--force]`
（不給 --platform 時依當前系統）。已存在且非 --force 時直接跳過。

來源與雜湊的研究依據見 docs/ffmpeg-bundling-research.md。升版：改下方
_TARGETS 的 URL 與 SHA256（雜湊取官方 .sha256 sidecar），跑一次本腳本驗證，
並同步更新 packaging/licenses/THIRD-PARTY-NOTICES.md 的版本號。

只用標準庫（zipfile 解 zip，故釘 zip 而非 7z）。下載先落 *.part 暫存、
驗完 SHA256 才解壓，中斷不會留下壞檔。
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VENDOR_DIR = PROJECT_ROOT / "packaging" / "vendor"

# gyan.dev 本站極慢（實測 ~50 KB/s），主來源用作者本人的 GitHub 鏡像
# （檔案 SHA256 與官網公布值一致，且下載後仍驗釘死的雜湊，來源不影響完整性）
_GYAN_ZIP = "ffmpeg-8.1.2-essentials_build.zip"


@dataclass(frozen=True)
class _Target:
    urls: tuple[str, ...]  # 依序嘗試
    sha256: str
    member: str  # zip 內的 ffmpeg 路徑
    dest: Path  # 解出後放哪


_TARGETS = {
    "windows": _Target(
        urls=(
            f"https://github.com/GyanD/codexffmpeg/releases/download/8.1.2/{_GYAN_ZIP}",
            f"https://www.gyan.dev/ffmpeg/builds/packages/{_GYAN_ZIP}",
        ),
        sha256="db580001caa24ac104c8cb856cd113a87b0a443f7bdf47d8c12b1d740584a2ec",
        member="ffmpeg-8.1.2-essentials_build/bin/ffmpeg.exe",
        dest=VENDOR_DIR / "windows-x64" / "ffmpeg.exe",
    ),
    "macos": _Target(
        urls=(
            "https://ffmpeg.martin-riedl.de/download/macos/arm64/1783011502_8.1.2/ffmpeg.zip",
        ),
        sha256="ef1aa60006c7b77ce170c1608c08d8e4ba1c30c5746f2ac986ded932d0ac2c3c",
        member="ffmpeg",
        dest=VENDOR_DIR / "macos-arm64" / "ffmpeg",
    ),
}


def _download(url: str, out: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=60) as resp, out.open("wb") as f:
        shutil.copyfileobj(resp, f, length=1 << 20)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(platform_key: str, force: bool = False) -> Path:
    target = _TARGETS[platform_key]
    if target.dest.exists() and not force:
        print(f"已存在，跳過：{target.dest}（--force 可重抓）")
        return target.dest

    with tempfile.TemporaryDirectory(prefix="ffmpeg-fetch-") as tmp:
        archive = Path(tmp) / "ffmpeg.zip"
        last_error: Exception | None = None
        for url in target.urls:
            print(f"下載 {url} ...")
            try:
                _download(url, archive)
                break
            except OSError as exc:
                last_error = exc
                print(f"  失敗：{exc}")
        else:
            raise SystemExit(f"所有來源都下載失敗：{last_error}")

        actual = _sha256(archive)
        if actual != target.sha256:
            raise SystemExit(
                f"SHA256 不符（供應鏈警報，勿使用該檔案）：\n"
                f"  期望 {target.sha256}\n  實際 {actual}"
            )
        print(f"SHA256 驗證通過：{actual}")

        target.dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as zf, zf.open(target.member) as src:
            with target.dest.open("wb") as dst:
                shutil.copyfileobj(src, dst)
    if platform_key == "macos":
        target.dest.chmod(0o755)
    size_mb = target.dest.stat().st_size / 1e6
    print(f"完成：{target.dest}（{size_mb:.1f} MB）")
    return target.dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--platform", choices=sorted(_TARGETS), default=None)
    parser.add_argument("--force", action="store_true", help="已存在也重新下載")
    args = parser.parse_args()

    key = args.platform or ("windows" if sys.platform == "win32" else "macos")
    fetch(key, force=args.force)


if __name__ == "__main__":
    main()
