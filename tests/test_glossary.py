"""術語表載入測試。"""

import pytest

from video_translate.core.glossary import load_glossary


def test_load_glossary(tmp_path):
    path = tmp_path / "glossary.yaml"
    path.write_text("進撃の巨人: 進擊的巨人\nEren: 艾連\n", encoding="utf-8")

    assert load_glossary(path) == {"進撃の巨人": "進擊的巨人", "Eren": "艾連"}


def test_load_glossary_empty_file(tmp_path):
    path = tmp_path / "glossary.yaml"
    path.write_text("", encoding="utf-8")

    assert load_glossary(path) == {}


def test_load_glossary_not_a_mapping(tmp_path):
    path = tmp_path / "glossary.yaml"
    path.write_text("- 進擊的巨人\n- 艾連\n", encoding="utf-8")

    with pytest.raises(ValueError, match="扁平 mapping"):
        load_glossary(path)


def test_load_glossary_non_string_value(tmp_path):
    path = tmp_path / "glossary.yaml"
    path.write_text("Eren:\n  zh: 艾連\n", encoding="utf-8")

    with pytest.raises(ValueError, match="字串"):
        load_glossary(path)


def test_load_glossary_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_glossary(tmp_path / "missing.yaml")
