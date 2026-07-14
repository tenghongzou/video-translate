"""CLI 進入點。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .core import pipeline
from .core.types import EngineSettings, Job, JobCancelled


def _print_progress(stage: str, done: int, total: int, detail: str) -> None:
    detail = detail.replace("\n", " ")
    if len(detail) > 60:
        detail = detail[:57] + "..."
    sys.stderr.write(f"\r\x1b[K[{stage}] {done}/{total} {detail}")
    sys.stderr.flush()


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
        "--engine", choices=["local", "claude", "claude-cli"], default="local",
        help="claude-cli 走本機 Claude Code 訂閱，不需 API key",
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
    return parser


def main() -> None:
    args = _build_parser().parse_args()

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

    try:
        out = pipeline.run(job, settings, _print_progress)
    except JobCancelled:
        sys.stderr.write("\n已取消\n")
        sys.exit(130)
    sys.stderr.write("\n")
    print(out)


if __name__ == "__main__":
    main()
