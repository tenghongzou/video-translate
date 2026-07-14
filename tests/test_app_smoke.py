"""app 層 offscreen 煙霧測試：視窗/對話框可建可關、keyring 與 job_id 對應正確。"""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QSettings  # noqa: E402

from video_translate.core.types import EngineSettings, Job  # noqa: E402


class FakeKeyring:
    """記憶體版 keyring，避免測試碰真系統金鑰圈。"""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, name: str) -> str | None:
        return self.store.get((service, name))

    def set_password(self, service: str, name: str, value: str) -> None:
        self.store[(service, name)] = value

    def delete_password(self, service: str, name: str) -> None:
        if (service, name) not in self.store:
            raise RuntimeError("password not found")
        del self.store[(service, name)]


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def no_model_download(monkeypatch):
    """煙霧測試不碰網路：內置模型一律視為已下載。

    預設引擎是 embedded，開窗健康檢查若發現模型缺失會自動啟動
    真實的 Hugging Face 下載（GgufDownloadWorker）——測試必須擋掉。
    """
    from video_translate.core import model_store

    monkeypatch.setattr(model_store, "has_gguf", lambda filename: True)


@pytest.fixture()
def temp_settings(monkeypatch, tmp_path):
    """把共用 QSettings 導向 tmp 的 ini 檔，不污染使用者設定。"""
    from video_translate.app import settings_dialog

    ini = tmp_path / "settings.ini"
    monkeypatch.setattr(
        settings_dialog,
        "open_settings",
        lambda: QSettings(str(ini), QSettings.Format.IniFormat),
    )
    return ini


@pytest.fixture()
def fake_keyring(monkeypatch):
    from video_translate.app import settings_dialog

    fk = FakeKeyring()
    monkeypatch.setattr(settings_dialog, "keyring", fk)
    return fk


# ---- 視窗/對話框煙霧 ----


def test_main_window_open_close(qapp, temp_settings, fake_keyring) -> None:
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()
    window.close()
    qapp.processEvents()


def test_settings_dialog_open_close(qapp, temp_settings, fake_keyring) -> None:
    from video_translate.app.settings_dialog import SettingsDialog

    dialog = SettingsDialog()
    dialog.show()
    qapp.processEvents()
    dialog.close()
    qapp.processEvents()


def test_main_window_then_dialog_no_crash(qapp, temp_settings, fake_keyring) -> None:
    """回歸：關窗後殘留的 QThread/queued signal 不得在後續 processEvents 崩潰。

    重現序列：MainWindow 開關 → GC → SettingsDialog 開關 → 反覆 processEvents。
    """
    import gc

    from video_translate.app.main_window import MainWindow
    from video_translate.app.settings_dialog import SettingsDialog

    for _ in range(3):
        window = MainWindow()
        window.show()
        qapp.processEvents()
        window.close()
        qapp.processEvents()
        del window
        gc.collect()

        dialog = SettingsDialog()
        dialog.show()
        qapp.processEvents()
        dialog.close()
        for _ in range(10):
            qapp.processEvents()


# ---- 設定儲存 / 載入 ----


def test_settings_dialog_save_and_load(qapp, temp_settings, fake_keyring) -> None:
    from video_translate.app import settings_dialog
    from video_translate.app.settings_dialog import SettingsDialog

    dialog = SettingsDialog()
    dialog._whisper_combo.setCurrentIndex(0)  # tiny
    dialog._local_url_edit.setText("http://localhost:9999/v1")
    dialog._local_model_edit.setText("my-model")
    dialog._claude_model_edit.setText("claude-opus-4-8")
    dialog._api_key_edit.setText("sk-test-123")
    dialog._cli_model_combo.setCurrentIndex(1)  # sonnet
    dialog._glossary_edit.setText("/tmp/glossary.yaml")
    dialog._format_combo.setCurrentIndex(1)  # vtt
    dialog._on_save()

    assert fake_keyring.store[("VideoTranslate", "claude_api_key")] == "sk-test-123"

    settings = settings_dialog.load_engine_settings()
    assert settings.whisper_model == "tiny"
    assert settings.local_base_url == "http://localhost:9999/v1"
    assert settings.local_model == "my-model"
    assert settings.claude_model == "claude-opus-4-8"
    assert settings.claude_api_key == "sk-test-123"
    assert settings.claude_cli_model == "sonnet"
    assert settings_dialog.load_output_format() == "vtt"
    assert settings_dialog.load_glossary_path() == Path("/tmp/glossary.yaml")


def test_settings_dialog_empty_key_deletes_and_tolerates_error(qapp, temp_settings, fake_keyring) -> None:
    from video_translate.app.settings_dialog import SettingsDialog

    # 已存 key → 清空後儲存應刪除
    fake_keyring.store[("VideoTranslate", "claude_api_key")] = "old"
    dialog = SettingsDialog()
    dialog._api_key_edit.setText("")
    dialog._on_save()
    assert ("VideoTranslate", "claude_api_key") not in fake_keyring.store

    # 再存一次（delete_password 會丟例外）→ 必須容忍不 crash
    dialog2 = SettingsDialog()
    dialog2._api_key_edit.setText("")
    dialog2._on_save()


def test_load_engine_settings_keyring_failure(qapp, temp_settings, monkeypatch) -> None:
    from video_translate.app import settings_dialog

    class BrokenKeyring:
        def get_password(self, service: str, name: str) -> str:
            raise RuntimeError("keychain locked")

    monkeypatch.setattr(settings_dialog, "keyring", BrokenKeyring())
    settings = settings_dialog.load_engine_settings()
    assert settings.claude_api_key is None
    # 其餘欄位回預設
    assert settings.whisper_model == EngineSettings().whisper_model


# ---- job_id 對應：清除已完成 / 重試 ----


def test_job_model_clear_finished_and_retry(qapp) -> None:
    from video_translate.app.job_model import JobQueueModel

    model = JobQueueModel()
    ids = model.add_jobs([Job(video_path=Path(f"{name}.mp4")) for name in "abc"])
    model.set_status(ids[0], "done", output_path=Path("a.zh-TW.srt"))
    model.set_status(ids[1], "error", error_message="boom")

    removed = model.clear_finished()
    assert sorted(removed) == sorted(ids[:2])
    assert model.rowCount() == 1
    assert model.item(0).job_id == ids[2]

    # 對已清除的 id 送事件必須是 no-op
    model.set_status(ids[0], "running")
    assert model.rowCount() == 1

    # 重試換發新 id，舊 id 失效
    model.set_status(ids[2], "cancelled")
    new_id = model.reset_for_retry(ids[2])
    assert new_id is not None and new_id != ids[2]
    assert model.item(0).status == "queued"
    assert model.row_of(ids[2]) is None
    assert model.row_of(new_id) == 0


# ---- worker：略過已移除的 queued 工作 ----


def test_worker_skips_removed_queued_job(qapp, monkeypatch, tmp_path) -> None:
    from video_translate.app import worker as worker_mod

    ran: list[str] = []

    def fake_run(job, settings, on_progress, should_cancel=None):  # noqa: ANN001, ANN202
        ran.append(job.video_path.name)
        return tmp_path / (job.video_path.stem + ".zh-TW.srt")

    monkeypatch.setattr(worker_mod.pipeline, "run", fake_run)

    worker = worker_mod.PipelineWorker()
    cancelled: list[int] = []
    finished: list[int] = []
    worker.jobCancelled.connect(cancelled.append)
    worker.jobFinished.connect(lambda job_id, _path: finished.append(job_id))

    worker.enqueue(1, Job(video_path=Path("a.mp4")), EngineSettings())
    worker.enqueue(2, Job(video_path=Path("b.mp4")), EngineSettings())
    worker.remove_queued(1)
    worker.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not (cancelled and finished):
            qapp.processEvents()
            time.sleep(0.01)
    finally:
        worker.stop()
        worker.wait(3000)
    qapp.processEvents()

    assert cancelled == [1]
    assert finished == [2]
    assert ran == ["b.mp4"]  # 被移除的 a.mp4 不會進 pipeline
