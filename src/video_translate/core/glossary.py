"""術語表載入：YAML 扁平 mapping（原文 → 譯文）。"""

from __future__ import annotations

from pathlib import Path

import yaml


def load_glossary(path: Path) -> dict[str, str]:
    """讀取術語表。空檔回傳 {}；檔案不存在丟 FileNotFoundError。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"術語表格式錯誤：{path} 應為扁平 mapping（原文: 譯文）")
    for key, value in data.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError(f"術語表格式錯誤：{path} 每一項的原文與譯文都必須是字串")
    return data
