"""佇列持久化：關窗時保存未完成工作，下次開啟自動續跑。

把「關窗＝毀滅」改成「關窗＝暫停」——過夜批次是核心情境，
使用者不該因為關了視窗就損失整批排程。

格式：user data 目錄下的 pending_queue.json，內容為 Job 欄位的
JSON 陣列；讀取時略過影片已不存在的項目，壞檔一律當成空佇列
（持久化是加分項，不能擋開窗）。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from video_translate.core.types import Job

_FORMAT_VERSION = 1
_logger = logging.getLogger(__name__)


def pending_path() -> Path:
    """待續跑佇列的存放路徑（測試可 monkeypatch 此函式）。"""
    from platformdirs import user_data_dir

    return Path(user_data_dir("VideoTranslate")) / "pending_queue.json"


def save_pending(jobs: list[Job]) -> None:
    """保存未完成工作；空清單等同 clear()。寫檔失敗靜默放棄。"""
    path = pending_path()
    if not jobs:
        clear()
        return
    payload = {
        "version": _FORMAT_VERSION,
        "jobs": [
            {
                "video_path": str(job.video_path),
                "source_lang": job.source_lang,
                "engine": job.engine,
                "bilingual": job.bilingual,
                "burn_in": job.burn_in,
                "output_path": str(job.output_path) if job.output_path else None,
                "glossary_path": str(job.glossary_path) if job.glossary_path else None,
            }
            for job in jobs
        ],
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        # 持久化失敗不能擋關窗，但要留下痕跡（現場問題唯一線索）
        _logger.warning("待續跑佇列寫入失敗：%s", path, exc_info=True)


def load_pending() -> list[Job]:
    """讀取待續跑佇列；檔案缺失/損壞回空清單，影片已不存在的項目略過。"""
    path = pending_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        raw_jobs = payload["jobs"]
    except FileNotFoundError:
        return []  # 沒有待續跑佇列是常態，不記 log
    except (OSError, ValueError, KeyError, TypeError):
        _logger.warning("待續跑佇列讀取失敗（視為空佇列）：%s", path, exc_info=True)
        return []
    jobs: list[Job] = []
    for raw in raw_jobs:
        try:
            video_path = Path(raw["video_path"])
            if not video_path.is_file():
                continue  # 影片被移走/刪除：無聲略過
            jobs.append(
                Job(
                    video_path=video_path,
                    source_lang=str(raw.get("source_lang", "auto")),
                    engine=str(raw.get("engine", "embedded")),
                    bilingual=bool(raw.get("bilingual", False)),
                    burn_in=bool(raw.get("burn_in", False)),
                    output_path=Path(raw["output_path"]) if raw.get("output_path") else None,
                    glossary_path=Path(raw["glossary_path"]) if raw.get("glossary_path") else None,
                )
            )
        except (KeyError, TypeError):
            continue  # 單筆壞資料不拖垮整批
    return jobs


def clear() -> None:
    try:
        pending_path().unlink(missing_ok=True)
    except OSError:
        pass
