"""CLI 進入點。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .core import pipeline
from .core.types import EngineSettings, Job, JobCancelled


_last_status_width = 0


def _status_line(line: str) -> None:
    """單行覆寫的進度輸出：只在互動終端顯示，重導向到檔案時不灌進度。

    不用 ANSI 控制碼（舊 cmd.exe 未啟用 VT 會顯示亂碼），改以 \r ＋
    空白補齊蓋掉前一行；寬度以 CJK 全形≈2 估算。
    """
    global _last_status_width
    if not sys.stderr.isatty():
        return
    width = sum(2 if ord(c) > 0xFF else 1 for c in line)
    pad = " " * max(0, _last_status_width - width)
    _last_status_width = width
    sys.stderr.write(f"\r{line}{pad}")
    sys.stderr.flush()


def _print_progress(stage: str, done: int, total: int, detail: str) -> None:
    detail = detail.replace("\n", " ")
    if len(detail) > 60:
        detail = detail[:57] + "..."
    _status_line(f"[{stage}] {done}/{total} {detail}")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="video-translate",
        description="影片自動字幕翻譯：日/英語音 → 台灣繁體中文 SRT/VTT；中文影片免翻譯直接輸出繁中字幕",
    )
    parser.add_argument("video", type=Path, help="輸入影片檔")
    parser.add_argument(
        "--source", choices=["auto", "ja", "en", "zh"], default="auto",
        help="來源語言；zh＝中文影片，不翻譯僅轉台灣繁體",
    )
    parser.add_argument(
        "--engine", choices=["embedded", "local", "claude", "claude-cli"], default="embedded",
        help="embedded=內置引擎，免安裝 Ollama（首次使用自動下載 4.3 GB 模型）；"
        "claude-cli 走本機 Claude Code 訂閱，不需 API key",
    )
    parser.add_argument("--bilingual", action="store_true", help="輸出雙語字幕（譯文+原文）")
    parser.add_argument("--burn-in", action="store_true", help="額外輸出燒錄字幕的影片（同名 .zh-TW.mp4）")
    parser.add_argument("--out", type=Path, default=None, help="輸出字幕路徑")
    parser.add_argument("--format", choices=["srt", "vtt"], default="srt", help="字幕格式")
    parser.add_argument("--glossary", type=Path, default=None, help="術語表 YAML（原文: 譯文）")
    parser.add_argument("--local-model", default=None)
    parser.add_argument("--local-url", default=None)
    parser.add_argument("--claude-model", default=None)
    parser.add_argument("--claude-cli-model", default=None, help="claude -p 的模型（haiku/sonnet/opus）")
    parser.add_argument("--whisper-model", default=None)
    parser.add_argument(
        "--cpu",
        action="store_true",
        help="內置引擎強制用 CPU（不使用 NVIDIA GPU）",
    )
    return parser


def _ensure_embedded_model(settings: EngineSettings) -> None:
    """內置引擎的 GGUF 模型未下載時先下載，進度以單行覆寫印到 stderr。

    model_store 延遲到此才 import，避免拖慢 --help 等不需要它的路徑。
    """
    from .core import model_store

    if model_store.has_gguf(settings.embedded_filename):
        return

    def _on_progress(done: int, total: int | None) -> None:
        if total:
            pct = done * 100 // total
            line = (
                f"[下載模型] {pct}% "
                f"{model_store.format_size(done)} / {model_store.format_size(total)}"
            )
        else:
            # 總大小未知時只顯示已下載量
            line = f"[下載模型] {model_store.format_size(done)}"
        _status_line(line)

    sys.stderr.write(
        f"首次使用內置引擎，下載模型 {settings.embedded_repo} / {settings.embedded_filename}\n"
    )
    try:
        model_store.download_gguf(
            settings.embedded_repo, settings.embedded_filename, on_progress=_on_progress
        )
    except KeyboardInterrupt:
        sys.stderr.write("\n已取消\n")
        sys.exit(130)
    except model_store.DownloadError as exc:
        sys.stderr.write(f"\n模型下載失敗：{exc}\n")
        sys.exit(1)
    sys.stderr.write("\n")


def main() -> None:
    args = _build_parser().parse_args()

    # Windows 上 stdout 重導向到檔案/管線時是 locale 編碼（cp950）且 strict：
    # 日文檔名（假名不在 Big5）會 UnicodeEncodeError。放寬為 replace
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    settings = EngineSettings()
    if args.local_model:
        settings.local_model = args.local_model
    if args.local_url:
        settings.local_base_url = args.local_url
    if args.claude_model:
        settings.claude_model = args.claude_model
    if args.claude_cli_model:
        settings.claude_cli_model = args.claude_cli_model
    if args.whisper_model:
        settings.whisper_model = args.whisper_model
    if args.cpu:
        settings.embedded_gpu = False

    # Job.resolved_output_path() 寫死 .srt → vtt 時在 CLI 層自組輸出路徑
    output_path = args.out
    if output_path is None and args.format == "vtt":
        output_path = args.video.with_name(args.video.stem + ".zh-TW.vtt")

    job = Job(
        video_path=args.video,
        source_lang=args.source,
        engine=args.engine,
        bilingual=args.bilingual,
        burn_in=args.burn_in,
        output_path=output_path,
        glossary_path=args.glossary,
    )

    # 內置引擎首次使用需先下載 GGUF 模型
    if args.engine == "embedded":
        _ensure_embedded_model(settings)

    from .core.audio import FfmpegNotFoundError
    from .core.model_store import DownloadError
    from .core.translator.base import TranslationError

    try:
        out = pipeline.run(job, settings, _print_progress)
    except (JobCancelled, KeyboardInterrupt):
        sys.stderr.write("\n已取消\n")
        sys.exit(130)
    except (
        FileNotFoundError,  # 影片檔不存在（fail-fast）
        TranslationError,  # 引擎不可用/翻譯失敗
        DownloadError,  # 模型下載失敗
        FfmpegNotFoundError,  # 燒錄缺 ffmpeg/libass
        RuntimeError,  # 無音軌、燒錄失敗等已知人話錯誤
    ) as exc:
        # 已知錯誤印人話訊息即可，原始 traceback 只會嚇到使用者；
        # 未知例外仍讓它冒出，traceback 對回報問題有用
        sys.stderr.write(f"\n處理失敗：{exc}\n")
        sys.exit(1)
    sys.stderr.write("\n")
    print(out)


if __name__ == "__main__":
    main()
