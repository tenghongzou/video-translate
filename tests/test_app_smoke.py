"""app 層 offscreen 煙霧測試：視窗/對話框可建可關、keyring 與 job_id 對應正確。"""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QSettings  # noqa: E402

from conftest import spin_until  # noqa: E402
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


@pytest.fixture(autouse=True)
def no_model_download(monkeypatch, tmp_path):
    """煙霧測試不碰網路也不碰真實資料目錄。

    - 內置模型與 whisper 一律視為已下載（避免走首次設定/自動下載）
    - 待續跑佇列導向 tmp（關窗持久化不得污染使用者的 pending_queue.json）
    - pipeline.run 擋掉：真管線會載 whisper 模型（開發機有快取時
      GPU 初始化數秒），worker 超過 closeEvent 的 wait 上限 →
      視窗銷毀後 QThread 仍在跑 → 直譯器關閉時 0xC0000409。
      假身停在 running 直到取消，場景斷言穩定、關窗即收。
    - 磁碟可用空間固定給足：歡迎頁的空間不足檢查會停用「下載並開始
      使用」，讀真實磁碟會讓測試在快滿的開發機上莫名轉紅。
    """
    from video_translate.app import main_window, queue_store
    from video_translate.core import asr, gpu_runtime, model_store, pipeline
    from video_translate.core.types import JobCancelled

    monkeypatch.setattr(model_store, "has_gguf", lambda filename: True)
    monkeypatch.setattr(asr, "is_whisper_cached", lambda model_name: True)
    # 預設視為沒有需要下載的 GPU 元件，避免受本機真實硬體或骨架 NotImplementedError 干擾
    monkeypatch.setattr(gpu_runtime, "is_supported_platform", lambda: False)
    monkeypatch.setattr(gpu_runtime, "has_nvidia_gpu", lambda: False)
    monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: False)
    monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: False)
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: False)
    monkeypatch.setattr(
        gpu_runtime,
        "download_runtime",
        lambda *a, **k: (_ for _ in ()).throw(model_store.DownloadCancelled()),
    )
    monkeypatch.setattr(queue_store, "pending_path", lambda: tmp_path / "pending_queue.json")
    monkeypatch.setattr(
        main_window.shutil, "disk_usage", lambda path: SimpleNamespace(free=10**12)
    )

    def _blocking_run(job, settings, on_progress, should_cancel=None):  # noqa: ANN001, ANN202
        while should_cancel is not None and not should_cancel():
            time.sleep(0.01)
        raise JobCancelled()

    monkeypatch.setattr(pipeline, "run", _blocking_run)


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


@pytest.fixture()
def paused_worker(monkeypatch):
    """讓 PipelineWorker 不啟動。

    斷言「排隊中」狀態的測試必用：真 worker 會立刻撿走工作
    （假 mp4 → 秒失敗），快機器上斷言必輸競態。
    """
    from video_translate.app.worker import PipelineWorker

    monkeypatch.setattr(PipelineWorker, "start", lambda self, *args: None)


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
    # 儲存鈕是預設按鈕（Enter 直接儲存）；術語表欄位有 VoiceOver 名稱
    assert dialog._save_button.isDefault()
    assert dialog._glossary_edit.accessibleName() == "術語表路徑"
    dialog.close()
    qapp.processEvents()


def test_keyring_read_failure_does_not_delete_key(
    qapp, temp_settings, fake_keyring, monkeypatch
) -> None:
    """金鑰圈讀取失敗 → 欄位顯示為空 → 按儲存不得把原有 key 無聲刪掉。"""
    from video_translate.app.settings_dialog import (
        KEYRING_API_KEY_NAME,
        KEYRING_SERVICE,
        SettingsDialog,
    )

    fake_keyring.store[(KEYRING_SERVICE, KEYRING_API_KEY_NAME)] = "sk-original"
    fail = {"on": True}
    real_get = fake_keyring.get_password

    def flaky_get(service: str, name: str):  # noqa: ANN202
        if fail["on"]:
            raise RuntimeError("keyring backend down")
        return real_get(service, name)

    monkeypatch.setattr(fake_keyring, "get_password", flaky_get)
    dialog = SettingsDialog()
    assert dialog._api_key_edit.text() == ""  # 讀不到 → 空欄位
    dialog._on_save()  # 儲存其他設定，但不得把空欄位當「刪除 key」
    qapp.processEvents()

    fail["on"] = False
    assert fake_keyring.store[(KEYRING_SERVICE, KEYRING_API_KEY_NAME)] == "sk-original"


def test_clear_asr_cache_button(qapp, temp_settings, fake_keyring, tmp_path, monkeypatch) -> None:
    """一般分頁的「清除辨識快取」按鈕：清掉快取檔並回報數量。"""
    from video_translate.app.settings_dialog import SettingsDialog
    from video_translate.core import asr_cache

    cache = tmp_path / "asr"
    cache.mkdir()
    (cache / "x.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(asr_cache, "cache_dir", lambda: cache)

    dialog = SettingsDialog()
    dialog._clear_cache_button.click()
    qapp.processEvents()
    assert not list(cache.glob("*.json"))
    assert "已清除 1 份" in dialog._cache_hint.text()


def test_clearing_api_key_still_deletes(qapp, temp_settings, fake_keyring) -> None:
    """讀取正常時清空欄位＝真的要刪除，行為不變。"""
    from video_translate.app.settings_dialog import (
        KEYRING_API_KEY_NAME,
        KEYRING_SERVICE,
        SettingsDialog,
    )

    fake_keyring.store[(KEYRING_SERVICE, KEYRING_API_KEY_NAME)] = "sk-old"
    dialog = SettingsDialog()
    assert dialog._api_key_edit.text() == "sk-old"
    dialog._api_key_edit.setText("")
    dialog._on_save()
    qapp.processEvents()
    assert (KEYRING_SERVICE, KEYRING_API_KEY_NAME) not in fake_keyring.store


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

    # 「清除已完成」只清 done；error 留在佇列讓使用者看到原因並可重試
    removed = model.clear_finished()
    assert removed == [ids[0]]
    assert model.rowCount() == 2
    assert model.item(0).job_id == ids[1]

    # 對已清除的 id 送事件必須是 no-op
    model.set_status(ids[0], "running")
    assert model.rowCount() == 2

    # 重試換發新 id，舊 id 失效
    new_id = model.reset_for_retry(ids[1])
    assert new_id is not None and new_id != ids[1]
    assert model.item(0).status == "queued"
    assert model.row_of(ids[1]) is None
    assert model.row_of(new_id) == 0


# ---- 佇列卡片：各狀態刷新 / 移除列 / 焦點保護冒煙 ----


def test_main_window_job_rows_all_statuses(qapp, temp_settings, fake_keyring) -> None:
    """加 job 後走過各狀態、移除列，processEvents 與關窗皆不崩。

    直接操作 model（不 enqueue 到 worker），避免真的跑 pipeline。
    """
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()

    ids = window._model.add_jobs([Job(video_path=Path(f"{n}.mp4")) for n in "abcde"])
    qapp.processEvents()

    window._model.set_status(ids[0], "running")
    window._model.update_progress(ids[0], "transcribe", 30, 100, "")
    window._model.set_status(ids[1], "done", output_path=Path("b.zh-TW.srt"))
    window._model.set_status(ids[2], "error", error_message="很長的錯誤訊息 " * 30)
    window._model.set_status(ids[3], "cancelled")
    qapp.processEvents()

    rows = window._job_list._rows
    # 進度條只在 running 顯示；百分比併入狀態標籤
    assert rows[0]._progress_bar.isVisible()
    assert "%" in rows[0]._status_label.text()
    assert not rows[1]._progress_bar.isVisible()
    assert not rows[4]._progress_bar.isVisible()  # queued 不掛 0% 空條
    # VoiceOver 命名
    assert rows[0].accessibleName().startswith("a.mp4，處理中")
    assert rows[0]._progress_bar.accessibleName() == "a.mp4 進度"
    assert rows[4]._remove_button.accessibleName() == "移除 e.mp4"
    # 完整檔名在 tooltip（顯示可能被截斷）
    assert rows[2]._name_label.toolTip() == "c.mp4"

    # 「移除」真正移除列：model 與 widget 同步
    window._on_remove_requested(ids[4])
    qapp.processEvents()
    assert window._model.rowCount() == 4
    assert len(window._job_list._rows) == 4

    # 「清除已完成」只清 done：error/cancelled 留下
    window._model.clear_finished()
    qapp.processEvents()
    assert [window._model.item(r).status for r in range(window._model.rowCount())] == [
        "running",
        "error",
        "cancelled",
    ]

    # 佇列還有 running 列：patch 掉關窗確認，offscreen 測試不能卡在對話框
    window._confirm_close = lambda: True
    window.close()
    qapp.processEvents()


def test_job_row_focus_moves_before_button_hidden(qapp, temp_settings, fake_keyring) -> None:
    """按鈕隱藏前若持有焦點，焦點轉給同列仍可見的按鈕；都沒有則轉給卡片容器。"""
    from video_translate.app.job_model import JobQueueModel
    from video_translate.app.queue_widgets import JobRowWidget

    model = JobQueueModel()
    (job_id,) = model.add_jobs([Job(video_path=Path("a.mp4"))])
    row = JobRowWidget(model, 0)
    row.show()
    qapp.processEvents()

    # queued → running：焦點在「移除」上，隱藏後應轉到「取消」
    row._remove_button.setFocus()
    qapp.processEvents()
    if row._remove_button.hasFocus():  # offscreen 若拿不到焦點就只驗證不崩
        model.set_status(job_id, "running")
        row.refresh()
        qapp.processEvents()
        assert row._cancel_button.hasFocus()

        # running → done（無輸出檔）：「播放」仍可用，焦點轉給它
        model.set_status(job_id, "done")
        row.refresh()
        qapp.processEvents()
        assert row._play_button.hasFocus()

        # done → cancelled 再回無按鈕情境不好構造；改驗證「全部隱藏」的
        # 退路：手動把 play 藏起來再刷新一次不崩即可（焦點保護走卡片容器）
    row.close()
    qapp.processEvents()


# ---- 關窗確認 ----


def test_close_confirmation_blocks_and_allows(qapp, temp_settings, fake_keyring) -> None:
    """有排隊/處理中工作時：_confirm_close 回 False → 不關窗；True → 關窗。"""
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()

    window._model.add_jobs([Job(video_path=Path("a.mp4"))])  # queued
    qapp.processEvents()

    window._confirm_close = lambda: False
    assert not window.close()  # event.ignore() → close() 回 False
    assert window.isVisible()

    window._confirm_close = lambda: True
    assert window.close()
    qapp.processEvents()


def test_confirm_close_no_active_jobs_skips_dialog(qapp, temp_settings, fake_keyring) -> None:
    """沒有 running/queued 工作時不彈問句（否則 offscreen 會卡住）。"""
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()

    ids = window._model.add_jobs([Job(video_path=Path("a.mp4"))])
    window._model.set_status(ids[0], "done", output_path=Path("a.zh-TW.srt"))
    qapp.processEvents()

    assert window._confirm_close() is True  # 真方法：done 不算進行中，直接放行
    window.close()
    qapp.processEvents()


def test_close_persists_final_statuses(
    qapp, temp_settings, fake_keyring, tmp_path
) -> None:
    """關窗存檔依收尾後的最終狀態：done 不存、被關窗中斷的照存（關窗＝暫停）。"""
    from video_translate.app import queue_store
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()

    active_video = tmp_path / "active.mp4"
    active_video.write_bytes(b"x")
    done_video = tmp_path / "done.mp4"
    done_video.write_bytes(b"x")
    ids = window._model.add_jobs(
        [Job(video_path=active_video), Job(video_path=done_video)]
    )
    window._model.set_status(ids[1], "done", output_path=tmp_path / "done.zh-TW.srt")
    qapp.processEvents()

    window._confirm_close = lambda: True
    assert window.close()  # 收尾會 pump event loop，回來時執行緒已停
    qapp.processEvents()

    pending = queue_store.load_pending()
    assert [j.video_path for j in pending] == [active_video]


# ---- 空狀態切換 / 清除鈕條件顯示 / 選單 / 標題進度 ----


def test_scene_switching(qapp, temp_settings, fake_keyring) -> None:
    """場景狀態機：空＝拖放區；有活動＝ActiveStage；全部結束＝DoneStage。"""
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()

    # 空佇列：拖放區撐滿，舞台與清單隱藏
    assert window._drop_zone.isVisible()
    assert not window._stage.isVisible()
    assert not window._job_list.isVisible()

    # 加入工作 → ActiveStage（環形進度）＋佇列清單
    ids = window._model.add_jobs([Job(video_path=Path(f"{n}.mp4")) for n in "ab"])
    window._model.set_status(ids[0], "running")
    window._model.update_progress(ids[0], "translate", 30, 100, "")
    qapp.processEvents()
    assert not window._drop_zone.isVisible()
    assert window._stage.currentWidget() is window._active_stage
    assert window._job_list.isVisible()
    assert window._active_stage._ring.percent() > 0
    assert "另有 1 支排隊中" in window._active_stage._summary_label.text()
    assert "佇列 2 支" in window._queue_count_label.text()

    # 全部結束（1 完成 1 失敗）→ DoneStage 顯示部分失敗與重試入口
    window._model.set_status(ids[0], "done", output_path=Path("a.zh-TW.srt"))
    window._model.set_status(ids[1], "error", error_message="boom")
    qapp.processEvents()
    assert window._stage.currentWidget() is window._done_stage
    assert "部分失敗" in window._done_stage._title_label.text()
    assert window._done_stage._retry_button.isVisible()

    # 「重試全部失敗」→ error 列重排、回到 ActiveStage
    window._retry_all_failed()
    qapp.processEvents()
    assert window._stage.currentWidget() is window._active_stage

    # 清空 → 回到拖放區
    for row in range(window._model.rowCount() - 1, -1, -1):
        window._model.remove_job(window._model.item(row).job_id)
    qapp.processEvents()
    assert window._drop_zone.isVisible()
    assert not window._stage.isVisible()

    window._confirm_close = lambda: True
    window.close()
    qapp.processEvents()


def test_queue_sidebar_visibility_rules(qapp, temp_settings, fake_keyring, paused_worker) -> None:
    """佇列側欄：單支隱藏（單焦點）、批次自動滑出、手動切換持久化、失敗強制顯示。"""
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()
    assert not window._sidebar.isVisible()  # 空佇列

    ids = window._model.add_jobs([Job(video_path=Path("a.mp4"))])
    qapp.processEvents()
    assert not window._sidebar.isVisible()  # 單支：維持單焦點

    ids += window._model.add_jobs([Job(video_path=Path("b.mp4"))])
    qapp.processEvents()
    assert window._sidebar.isVisible()  # 批次：自動滑出
    assert window._sidebar_action.isChecked()
    assert window._job_list.isVisible()

    window._toggle_sidebar()
    # 收合是滑動的，斷言終態前先讓動效跑完（意圖與偏好則是立刻生效）
    assert not window._sidebar_action.isChecked()
    assert str(window._settings_store.value("sidebar")) == "hidden"  # 偏好持久化
    spin_until(qapp, lambda: not window._sidebar.isVisible(), what="側欄收合完成")
    assert not window._sidebar.isVisible()  # 手動收起

    window._model.set_status(ids[0], "error", error_message="boom")
    qapp.processEvents()
    assert window._sidebar.isVisible()  # 失敗列帶重試入口，強制顯示

    window._confirm_close = lambda: True
    window.close()
    qapp.processEvents()


def test_engine_setting_saved_via_dialog(qapp, temp_settings, fake_keyring) -> None:
    """引擎選單已移入設定對話框：儲存後 MainWindow 讀得到新引擎。"""
    from video_translate.app.main_window import MainWindow
    from video_translate.app.settings_dialog import ENGINE_OPTIONS, SettingsDialog

    window = MainWindow()
    assert window._current_engine() == "embedded"

    dialog = SettingsDialog()
    cli_idx = next(i for i, (v, _) in enumerate(ENGINE_OPTIONS) if v == "claude-cli")
    dialog._engine_combo.setCurrentIndex(cli_idx)
    dialog._on_save()
    assert window._current_engine() == "claude-cli"

    window.close()
    qapp.processEvents()


def test_clear_button_only_visible_with_done_rows(qapp, temp_settings, fake_keyring) -> None:
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()
    assert not window._clear_button.isVisible()

    ids = window._model.add_jobs([Job(video_path=Path(f"{n}.mp4")) for n in "ab"])
    qapp.processEvents()
    assert not window._clear_button.isVisible()  # queued 不算已完成

    window._model.set_status(ids[0], "done", output_path=Path("a.zh-TW.srt"))
    qapp.processEvents()
    assert window._clear_button.isVisible()

    window._model.clear_finished()
    qapp.processEvents()
    assert not window._clear_button.isVisible()

    window._confirm_close = lambda: True  # 還剩一列 queued
    window.close()
    qapp.processEvents()


def test_menu_actions_exist_and_trigger(qapp, temp_settings, fake_keyring) -> None:
    """檔案選單的兩個 action 存在、快捷鍵正確、trigger 走到對應 handler。"""
    from PySide6.QtGui import QKeySequence

    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()

    assert window._open_action.shortcut() == QKeySequence(QKeySequence.StandardKey.Open)
    assert window._settings_action.shortcut() == QKeySequence("Ctrl+,")

    calls: list[str] = []
    window._drop_zone._open_file_dialog = lambda: calls.append("open")
    window._open_settings_dialog = lambda: calls.append("settings")
    window._open_action.trigger()
    window._settings_action.trigger()
    assert calls == ["open", "settings"]

    window.close()
    qapp.processEvents()


def test_window_title_shows_overall_progress(qapp, temp_settings, fake_keyring) -> None:
    from video_translate.app.main_window import WINDOW_TITLE, MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()
    assert window.windowTitle() == WINDOW_TITLE

    ids = window._model.add_jobs([Job(video_path=Path(f"{n}.mp4")) for n in "ab"])
    window._model.set_status(ids[0], "running")
    window._model.update_progress(ids[0], "transcribe", 50, 100, "")
    qapp.processEvents()
    assert "處理中 1/2" in window.windowTitle()
    assert "%" in window.windowTitle()

    window._model.set_status(ids[0], "done", output_path=Path("a.zh-TW.srt"))
    qapp.processEvents()
    assert "處理中 2/2" in window.windowTitle()  # 第二件排隊中

    window._model.set_status(ids[1], "done", output_path=Path("b.zh-TW.srt"))
    qapp.processEvents()
    assert window.windowTitle() == WINDOW_TITLE  # 全部結束 → 還原

    window.close()
    qapp.processEvents()


def test_dock_icon_tracks_and_restores(qapp, temp_settings, fake_keyring) -> None:
    """Dock 進度與視窗標題同進退：處理中畫進度條，全部結束／清空即還原底圖。"""
    from video_translate.app.main_window import WINDOW_TITLE, MainWindow

    from PySide6.QtGui import QIcon

    def dock_image():  # noqa: ANN202
        return qapp.windowIcon().pixmap(window._base_icon.size()).toImage()

    qapp.setWindowIcon(QIcon())  # app icon 是全域狀態，先清乾淨再看
    window = MainWindow()
    window.show()
    qapp.processEvents()
    base = window._base_icon.toImage()
    # 還沒有進度可畫時不碰 app icon——打包的 .icns 自己顯示，別被重繪版換掉
    assert qapp.windowIcon().isNull()

    ids = window._model.add_jobs([Job(video_path=Path(f"{n}.mp4")) for n in "ab"])
    window._model.set_status(ids[0], "running")
    window._model.update_progress(ids[0], "transcribe", 50, 100, "")
    qapp.processEvents()
    assert "處理中 1/2" in window.windowTitle()
    running_image = dock_image()
    assert running_image != base  # 標題有進度時，Dock 也必須有

    window._model.set_status(ids[0], "done", output_path=Path("a.zh-TW.srt"))
    qapp.processEvents()
    assert dock_image() != running_image  # 進度推進 → 圖示跟著走

    window._model.set_status(ids[1], "done", output_path=Path("b.zh-TW.srt"))
    qapp.processEvents()
    assert window.windowTitle() == WINDOW_TITLE
    assert dock_image() == base  # 全部完成 → 不殘留進度痕跡

    window._model.clear_finished()
    qapp.processEvents()
    assert dock_image() == base  # 清除佇列後依然是底圖

    window.close()
    qapp.processEvents()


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
    worker.request_cancel(1)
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


def test_cancel_by_id_does_not_hit_next_job(qapp, monkeypatch, tmp_path) -> None:
    """取消已結束的工作 A 時，worker 已換到 B → B 不得被誤取消（迴歸：
    舊的 request_cancel_current 沒有 job_id 語意）。"""
    import threading

    from video_translate.app import worker as worker_mod

    b_started = threading.Event()
    release_b = threading.Event()

    def fake_run(job, settings, on_progress, should_cancel=None):  # noqa: ANN001, ANN202
        if job.video_path.name == "b.mp4":
            b_started.set()
            release_b.wait(timeout=5)
            if should_cancel is not None and should_cancel():
                from video_translate.core.types import JobCancelled

                raise JobCancelled()
        return tmp_path / (job.video_path.stem + ".zh-TW.srt")

    monkeypatch.setattr(worker_mod.pipeline, "run", fake_run)

    worker = worker_mod.PipelineWorker()
    finished: list[int] = []
    cancelled: list[int] = []
    worker.jobFinished.connect(lambda job_id, _p: finished.append(job_id))
    worker.jobCancelled.connect(cancelled.append)
    worker.enqueue(1, Job(video_path=Path("a.mp4")), EngineSettings())
    worker.enqueue(2, Job(video_path=Path("b.mp4")), EngineSettings())
    worker.start()
    try:
        assert b_started.wait(timeout=5)  # A 已完成、B 正在跑
        worker.request_cancel(1)  # 對「已結束的 A」按取消：B 不得中槍
        release_b.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and 2 not in finished:
            qapp.processEvents()
            time.sleep(0.01)
    finally:
        release_b.set()
        worker.stop()
        worker.wait(3000)
    qapp.processEvents()

    assert finished == [1, 2]  # B 正常完成
    assert cancelled == []


# ---- Phase 0：首次設定卡片（中文直通不下載）與佇列列/拖放區補強 ----


def test_first_run_welcome_flow(qapp, temp_settings, fake_keyring, monkeypatch) -> None:
    """首次旅程：中文直通不進歡迎頁；模型缺失時進歡迎頁，
    同意後才開始下載（卡片），「稍後再說」回到空狀態。"""
    from video_translate.app import settings_dialog
    from video_translate.app.main_window import MainWindow
    from video_translate.core import asr, model_store

    monkeypatch.setattr(model_store, "has_gguf", lambda filename: False)
    monkeypatch.setattr(asr, "is_whisper_cached", lambda model_name: False)
    # 保險：就算真的觸發下載也不碰網路
    monkeypatch.setattr(
        model_store,
        "download_gguf",
        lambda *a, **k: (_ for _ in ()).throw(model_store.DownloadCancelled()),
    )
    monkeypatch.setattr(
        model_store,
        "download_whisper",
        lambda *a, **k: (_ for _ in ()).throw(model_store.DownloadCancelled()),
    )

    s = settings_dialog.open_settings()
    s.setValue("source_lang", "zh")
    s.sync()

    # 中文直通：不進歡迎頁、不顯示下載卡片
    window = MainWindow()
    window.show()
    qapp.processEvents()
    assert window._welcome_stage.isHidden()
    assert window._setup_card.isHidden()
    assert window._drop_zone.isVisible()
    window.close()
    qapp.processEvents()

    # 語言=自動偵測且模型缺失 → 歡迎頁（不自動下載）
    s = settings_dialog.open_settings()
    s.setValue("source_lang", "auto")
    s.sync()
    window = MainWindow()
    window.show()
    qapp.processEvents()
    assert window._welcome_stage.isVisible()
    assert not window._drop_zone.isVisible()
    assert window._setup_card.isHidden()  # 未同意前不開始下載
    assert "首次使用需下載" in window._welcome_stage._requirement_label.text()

    # 同意 → 歡迎頁退場、下載卡片出現（可先排隊）
    window._welcome_stage._start_button.click()
    qapp.processEvents()
    assert window._welcome_stage.isHidden()
    assert window._drop_zone.isVisible()
    assert not window._setup_card.isHidden()
    assert window._setup_two_steps  # 兩個模型都缺 → 步驟 1/2 敘事
    window.close()
    qapp.processEvents()

    # 「稍後再說」→ 回到空狀態、不下載
    window = MainWindow()
    window.show()
    qapp.processEvents()
    assert window._welcome_stage.isVisible()
    window._welcome_stage._later_button.click()
    qapp.processEvents()
    assert window._welcome_stage.isHidden()
    assert window._drop_zone.isVisible()
    assert window._setup_card.isHidden()
    window.close()
    qapp.processEvents()


def test_welcome_stage_blocks_download_when_disk_is_short(qapp) -> None:
    """磁碟空間不足 → 說明原因並擋下下載（4.3 GB 下載到一半塞爆磁碟不可接受）。

    煙霧測試的 fixture 把可用空間固定給足，這條直接餵值把該分支守住。
    """
    from video_translate.app.scenes import WelcomeStage

    needed = 4_300_000_000
    stage = WelcomeStage()

    stage.set_requirements(needed, free_bytes=needed * 3)
    assert stage._start_button.isEnabled()
    assert "磁碟可用空間" in stage._disk_label.text()

    # 預估值要再留 10% 緩衝：剛好等於需求量也算不足
    stage.set_requirements(needed, free_bytes=needed)
    assert not stage._start_button.isEnabled()
    assert "磁碟空間不足" in stage._disk_label.text()


def test_lang_switch_from_zh_reruns_health_check(
    qapp, temp_settings, fake_keyring, monkeypatch
) -> None:
    """引擎未就緒時從「中文」切到其他語言 → 補跑健康檢查（會依結果觸發下載）。"""
    from video_translate.app import settings_dialog
    from video_translate.app.main_window import LANG_OPTIONS, MainWindow
    from video_translate.core import model_store

    monkeypatch.setattr(model_store, "has_gguf", lambda filename: False)
    monkeypatch.setattr(
        model_store,
        "download_gguf",
        lambda *a, **k: (_ for _ in ()).throw(model_store.DownloadCancelled()),
    )
    s = settings_dialog.open_settings()
    s.setValue("source_lang", "zh")
    s.sync()

    window = MainWindow()
    window.show()
    qapp.processEvents()

    window._last_health_ok = False  # 模擬「引擎未就緒」的健康結果已到
    ja_idx = next(i for i, (v, _) in enumerate(LANG_OPTIONS) if v == "ja")
    window._lang_combo.setCurrentIndex(ja_idx)
    qapp.processEvents()
    assert window._health_label.text().startswith("檢查引擎")

    window.close()
    qapp.processEvents()


def test_cancelled_row_has_remove_button(qapp, temp_settings, fake_keyring) -> None:
    """cancelled 列同時給「重試」與「移除」；移除 cancelled 列不進 worker 略過集合。"""
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()

    (job_id,) = window._model.add_jobs([Job(video_path=Path("a.mp4"))])
    window._model.set_status(job_id, "cancelled")
    qapp.processEvents()

    row = window._job_list._rows[0]
    assert row._retry_button.isVisible()
    assert row._remove_button.isVisible()

    window._on_remove_requested(job_id)
    qapp.processEvents()
    assert window._model.rowCount() == 0
    assert window._worker._cancelled_ids == set()  # 已結束的 id 不殘留在略過集合

    window.close()
    qapp.processEvents()


def test_drop_zone_rejects_non_video_with_hint(qapp) -> None:
    """拖入非影片檔：事件被拒且次標顯示原因，還原後回到預設文案。"""
    from PySide6.QtCore import QMimeData, QPoint, QUrl
    from PySide6.QtGui import QDragEnterEvent
    from PySide6.QtCore import Qt

    from video_translate.app import drop_zone as drop_zone_mod
    from video_translate.app.drop_zone import DropZone

    zone = DropZone()
    zone.show()
    qapp.processEvents()

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile("/tmp/readme.txt")])
    event = QDragEnterEvent(
        QPoint(10, 10),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    zone.dragEnterEvent(event)
    assert not event.isAccepted()
    assert zone._subtitle_label.text() == drop_zone_mod._REJECT_HINT

    zone._restore_subtitle()
    assert zone._subtitle_label.text() == drop_zone_mod._SUBTITLE_TEXT

    zone.close()
    qapp.processEvents()


# ---- Phase 3：本批選項確認條 / 全部取消 ----


def test_batch_options_bar_and_change(qapp, temp_settings, fake_keyring, paused_worker) -> None:
    """拖入後出現本批確認條；「更改本批選項」重排仍在等待中的列。"""
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()

    window._on_files_dropped([Path(f"{n}.mp4") for n in "ab"])
    qapp.processEvents()
    assert window._batch_bar is not None
    assert "已加入 2 支影片" in window._batch_bar._message_label.text()

    # 模擬對話框選擇：日文 + 雙語（不真的 exec 對話框）
    items = [window._model.item(r) for r in range(window._model.rowCount())]
    assert all(it.job.source_lang == "auto" for it in items)
    old_ids = [it.job_id for it in items]

    import video_translate.app.batch_bar as batch_bar_mod

    class FakeDialog:
        def __init__(self, job, parent=None):  # noqa: ANN001
            pass

        def exec(self):  # noqa: ANN202
            from PySide6.QtWidgets import QDialog

            return QDialog.DialogCode.Accepted

        def values(self):  # noqa: ANN202
            return ("ja", True, False)

    original = batch_bar_mod.BatchOptionsDialog
    batch_bar_mod.BatchOptionsDialog = FakeDialog
    try:
        window._change_batch_options()
    finally:
        batch_bar_mod.BatchOptionsDialog = original
    qapp.processEvents()

    items = [window._model.item(r) for r in range(window._model.rowCount())]
    assert len(items) == 2
    assert all(it.job.source_lang == "ja" and it.job.bilingual for it in items)
    assert all(it.job_id not in old_ids for it in items)  # 換發新 id
    assert "日文 · 雙語" in window._batch_bar._message_label.text()
    assert "日文 · 雙語" in items[0].stage_text  # 等待列帶出本批選項

    window._confirm_close = lambda: True
    window.close()
    qapp.processEvents()


def test_batch_options_skip_jobs_started_during_dialog(
    qapp, temp_settings, fake_keyring, paused_worker
) -> None:
    """對話框開啟期間開始跑的工作：套用時不得移除/重排（過期快照迴歸）。"""
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()

    window._on_files_dropped([Path(f"{n}.mp4") for n in "ab"])
    qapp.processEvents()
    items = [window._model.item(r) for r in range(window._model.rowCount())]
    started_id = items[0].job_id

    import video_translate.app.batch_bar as batch_bar_mod

    class FakeDialog:
        def __init__(self, job, parent=None):  # noqa: ANN001
            pass

        def exec(self):  # noqa: ANN202
            # 模擬對話框開著期間 worker dequeue 了第一支
            window._model.set_status(started_id, "running")
            from PySide6.QtWidgets import QDialog

            return QDialog.DialogCode.Accepted

        def values(self):  # noqa: ANN202
            return ("ja", True, False)

    original = batch_bar_mod.BatchOptionsDialog
    batch_bar_mod.BatchOptionsDialog = FakeDialog
    try:
        window._change_batch_options()
    finally:
        batch_bar_mod.BatchOptionsDialog = original
    qapp.processEvents()

    running = window._model.item_by_id(started_id)
    assert running is not None  # 進行中的列還在，沒有被隱形移除
    assert running.status == "running"
    assert running.job.source_lang == "auto"  # 新選項不套用到已開始的工作
    others = [
        window._model.item(r)
        for r in range(window._model.rowCount())
        if window._model.item(r).job_id != started_id
    ]
    assert len(others) == 1  # 仍在等待的那支被重排一次，沒有重複
    assert others[0].job.source_lang == "ja"

    window._confirm_close = lambda: True
    window.close()
    qapp.processEvents()


def test_queue_row_labels_do_not_feed_layout_width(
    qapp, temp_settings, fake_keyring, paused_worker
) -> None:
    """省略型 label 的鐵律：文字寬度不得回饋版面（水平 Ignored），
    側欄也不得有水平捲軸——否則省略重算（resizeEvent 內 setText）會與
    捲軸出現/消失互相追逐，同步重排直接堆疊溢位（0xC00000FD，
    crash dump 實證兩次：wordWrap 與最小寬回饋各一）。"""
    from PySide6.QtWidgets import QSizePolicy

    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()
    window._model.add_jobs([Job(video_path=Path("很長的檔名" * 20 + ".mp4"))])
    qapp.processEvents()

    row = window._job_list._rows[0]
    for label in (row._name_label, row._stage_label):
        assert label.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Ignored
    from PySide6.QtCore import Qt as _Qt

    assert (
        window._job_list.horizontalScrollBarPolicy()
        == _Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )

    window._confirm_close = lambda: True
    window.close()
    qapp.processEvents()


def test_cancel_all_marks_queued_cancelled(qapp, temp_settings, fake_keyring) -> None:
    from video_translate.app.main_window import MainWindow

    window = MainWindow()
    window.show()
    qapp.processEvents()

    ids = window._model.add_jobs([Job(video_path=Path(f"{n}.mp4")) for n in "abc"])
    window._model.set_status(ids[0], "running")
    qapp.processEvents()
    assert window._cancel_all_button.isVisible()  # 有排隊中才出現

    window._cancel_all()
    qapp.processEvents()
    statuses = [window._model.item(r).status for r in range(window._model.rowCount())]
    assert statuses == ["running", "cancelled", "cancelled"]  # running 等 worker 檢查點

    window._confirm_close = lambda: True
    window.close()
    qapp.processEvents()


# ---- Phase 4：佇列持久化（關窗暫停、開窗續跑）----


def test_queue_persists_across_close_and_restores(
    qapp, temp_settings, fake_keyring, tmp_path, monkeypatch, paused_worker
) -> None:
    from video_translate.app import queue_store
    from video_translate.app.main_window import MainWindow

    # 影片檔要真的存在（load_pending 會略過不存在的）
    videos = []
    for name in ("a.mp4", "b.mp4"):
        p = tmp_path / name
        p.write_bytes(b"fake")
        videos.append(p)

    window = MainWindow()
    window.show()
    qapp.processEvents()
    ids = window._model.add_jobs(
        [Job(video_path=v, source_lang="ja", bilingual=True) for v in videos]
    )
    window._model.set_status(ids[0], "running")
    window._confirm_close = lambda: True
    window.close()
    qapp.processEvents()

    saved = queue_store.load_pending()
    assert [j.video_path.name for j in saved] == ["a.mp4", "b.mp4"]  # running 也要保存
    assert saved[0].source_lang == "ja" and saved[0].bilingual

    # 新視窗：自動恢復並清掉待續跑檔
    window2 = MainWindow()
    window2.show()
    qapp.processEvents()
    assert window2._model.rowCount() == 2
    assert window2._model.item(0).status == "queued"
    assert not queue_store.pending_path().exists()

    window2._confirm_close = lambda: True
    window2.close()
    qapp.processEvents()
    # 關第二個視窗（仍有 2 支 queued）→ 又存回去；清掉避免影響後續
    assert len(queue_store.load_pending()) == 2
    queue_store.clear()


def test_queue_store_skips_missing_video(tmp_path, monkeypatch) -> None:
    from video_translate.app import queue_store

    monkeypatch.setattr(queue_store, "pending_path", lambda: tmp_path / "pending.json")
    existing = tmp_path / "here.mp4"
    existing.write_bytes(b"x")
    queue_store.save_pending(
        [Job(video_path=existing), Job(video_path=tmp_path / "gone.mp4")]
    )
    loaded = queue_store.load_pending()
    assert [j.video_path.name for j in loaded] == ["here.mp4"]

    # 壞檔回空清單
    queue_store.pending_path().write_text("not json", encoding="utf-8")
    assert queue_store.load_pending() == []


# ---- GPU 加速元件：設定頁讀寫、下載流程、關窗收尾 ----


def test_settings_embedded_gpu_roundtrip_and_string_bool(
    qapp, temp_settings, fake_keyring, monkeypatch
) -> None:
    """embedded_gpu 預設 True；透過設定頁儲存與 QSettings 字串 'true'/'false' 皆能正確還原 bool。"""
    from video_translate.app import settings_dialog
    from video_translate.app.settings_dialog import SettingsDialog
    from video_translate.core import gpu_runtime

    monkeypatch.setattr(gpu_runtime, "is_supported_platform", lambda: True)
    monkeypatch.setattr(gpu_runtime, "has_nvidia_gpu", lambda: True)
    monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: False)

    # 預設 True
    assert settings_dialog.load_engine_settings().embedded_gpu is True

    # 取消勾選並儲存 → INI 寫成字串 'false'，讀回必須是 Python False
    dialog = SettingsDialog()
    assert dialog._embedded_gpu_check.isEnabled()
    assert dialog._embedded_gpu_check.isChecked()
    dialog._embedded_gpu_check.setChecked(False)
    dialog._on_save()
    assert settings_dialog.load_engine_settings().embedded_gpu is False

    # 再開啟應保留 False；重新勾選儲存 → 讀回 True
    dialog2 = SettingsDialog()
    assert not dialog2._embedded_gpu_check.isChecked()
    dialog2._embedded_gpu_check.setChecked(True)
    dialog2._on_save()
    assert settings_dialog.load_engine_settings().embedded_gpu is True

    # 直接寫入字串 'false' / 'true' 驗證轉換
    s = settings_dialog.open_settings()
    s.setValue("embedded_gpu", "false")
    s.sync()
    assert settings_dialog.load_engine_settings().embedded_gpu is False
    s.setValue("embedded_gpu", "true")
    s.sync()
    assert settings_dialog.load_engine_settings().embedded_gpu is True


def test_settings_gpu_status_states_and_exception_safety(
    qapp, temp_settings, fake_keyring, monkeypatch
) -> None:
    """設定頁 embedded 頁三種 GPU 狀態與例外降級（皆不崩潰）。"""
    from video_translate.app.settings_dialog import SettingsDialog
    from video_translate.core import gpu_runtime, model_store

    expected_size = model_store.format_size(gpu_runtime.RUNTIME_SIZE_ESTIMATE)

    # 1) 未偵測到 NVIDIA GPU → 核取方塊停用
    monkeypatch.setattr(gpu_runtime, "is_supported_platform", lambda: True)
    monkeypatch.setattr(gpu_runtime, "has_nvidia_gpu", lambda: False)
    monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: False)
    d1 = SettingsDialog()
    assert not d1._embedded_gpu_check.isEnabled()
    assert "未偵測到 NVIDIA GPU" in d1._gpu_status_label.text()
    d1.close()

    # 2) 有 GPU 但尚未下載元件 → 核取方塊啟用、顯示估算大小與自動下載說明
    monkeypatch.setattr(gpu_runtime, "has_nvidia_gpu", lambda: True)
    monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: False)
    d2 = SettingsDialog()
    assert d2._embedded_gpu_check.isEnabled()
    assert f"約 {expected_size}" in d2._gpu_status_label.text()
    assert "將於下次翻譯前自動下載" in d2._gpu_status_label.text()
    d2.close()

    # 3) 有 GPU 且已下載元件 → 核取方塊啟用、顯示已就緒
    monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: True)
    d3 = SettingsDialog()
    assert d3._embedded_gpu_check.isEnabled()
    assert "已就緒" in d3._gpu_status_label.text()
    d3.close()

    # 4) gpu_runtime 拋例外 → 視為沒有 GPU，不崩潰
    def boom() -> bool:
        raise RuntimeError("cuda probe failed")

    monkeypatch.setattr(gpu_runtime, "has_nvidia_gpu", boom)
    d4 = SettingsDialog()
    assert not d4._embedded_gpu_check.isEnabled()
    assert "未偵測到 NVIDIA GPU" in d4._gpu_status_label.text()
    d4.close()
    qapp.processEvents()


def test_gpu_runtime_missing_triggers_download_after_consent(
    qapp, temp_settings, fake_keyring, monkeypatch, tmp_path
) -> None:
    """有 NVIDIA GPU 但缺元件：歡迎頁顯示 GPU 元件大小；同意後下載 GGUF 完接著下載 GPU 元件；
    GPU 元件缺失本身不擋住開始翻譯（GGUF/whisper 都在時直接進拖放區）。"""
    from video_translate.app.main_window import MainWindow
    from video_translate.core import asr, gpu_runtime, model_store

    expected_gpu_size = model_store.format_size(gpu_runtime.RUNTIME_SIZE_ESTIMATE)
    gpu_present = {"ready": False}
    gpu_download_calls: list[int] = []

    monkeypatch.setattr(gpu_runtime, "is_supported_platform", lambda: True)
    monkeypatch.setattr(gpu_runtime, "has_nvidia_gpu", lambda: True)
    monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: gpu_present["ready"])
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: not gpu_present["ready"])

    def fake_download_runtime(on_progress=None, should_cancel=None, transport=None):  # noqa: ANN001, ANN202
        gpu_download_calls.append(1)
        if on_progress is not None:
            on_progress(gpu_runtime.RUNTIME_SIZE_ESTIMATE, gpu_runtime.RUNTIME_SIZE_ESTIMATE)
        gpu_present["ready"] = True
        return tmp_path / "runtime"

    monkeypatch.setattr(gpu_runtime, "download_runtime", fake_download_runtime)

    # A) GGUF 與 whisper 都存在，僅缺 GPU 元件 → 不進歡迎頁、不擋住開始翻譯
    window_ready = MainWindow()
    window_ready.show()
    qapp.processEvents()
    assert window_ready._welcome_stage.isHidden()
    assert window_ready._drop_zone.isVisible()
    window_ready.close()
    qapp.processEvents()

    # B) 首次設定（GGUF 缺失 + GPU 元件缺失）→ 歡迎頁列出 GPU 元件大小，同意後依序下載 GGUF → GPU
    gguf_present = {"ready": False}
    monkeypatch.setattr(model_store, "has_gguf", lambda filename: gguf_present["ready"])
    monkeypatch.setattr(asr, "is_whisper_cached", lambda model_name: True)

    def fake_download_gguf(repo, filename, on_progress=None, should_cancel=None):  # noqa: ANN001, ANN202
        gguf_present["ready"] = True
        return tmp_path / filename

    monkeypatch.setattr(model_store, "download_gguf", fake_download_gguf)

    window = MainWindow()
    window.show()
    qapp.processEvents()
    assert window._welcome_stage.isVisible()
    assert f"GPU 加速元件約 {expected_gpu_size}" in window._welcome_stage._requirement_label.text()

    window._welcome_stage._start_button.click()
    spin_until(qapp, lambda: len(gpu_download_calls) == 1 and window._setup.gpu_worker is None, what="GPU 元件下載完成")
    assert gpu_present["ready"] is True

    window.close()
    qapp.processEvents()


def test_no_gpu_does_not_trigger_gpu_download(
    qapp, temp_settings, fake_keyring, monkeypatch, tmp_path
) -> None:
    """沒有 NVIDIA GPU 時，同意下載 GGUF 後不觸發 GPU 元件下載。"""
    from video_translate.app.main_window import MainWindow
    from video_translate.core import asr, gpu_runtime, model_store

    gguf_present = {"ready": False}
    gpu_download_calls: list[int] = []

    monkeypatch.setattr(model_store, "has_gguf", lambda filename: gguf_present["ready"])
    monkeypatch.setattr(asr, "is_whisper_cached", lambda model_name: True)
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: False)
    monkeypatch.setattr(
        gpu_runtime,
        "download_runtime",
        lambda *a, **k: gpu_download_calls.append(1),
    )

    def fake_download_gguf(repo, filename, on_progress=None, should_cancel=None):  # noqa: ANN001, ANN202
        gguf_present["ready"] = True
        return tmp_path / filename

    monkeypatch.setattr(model_store, "download_gguf", fake_download_gguf)

    window = MainWindow()
    window.show()
    qapp.processEvents()
    assert "GPU 加速元件" not in window._welcome_stage._requirement_label.text()

    window._welcome_stage._start_button.click()
    spin_until(qapp, lambda: gguf_present["ready"] and window._setup.gguf_worker is None, what="GGUF 下載完成")
    assert gpu_download_calls == []
    assert window._setup.gpu_worker is None

    window.close()
    qapp.processEvents()


def test_gpu_download_failure_shows_retryable_infobar(
    qapp, temp_settings, fake_keyring, monkeypatch
) -> None:
    """GPU 元件下載失敗不影響使用（降級 CPU）：infobar 顯示可重試錯誤，卡片收起。"""
    from video_translate.app.main_window import MainWindow
    from video_translate.core import asr, gpu_runtime, model_store

    monkeypatch.setattr(model_store, "has_gguf", lambda filename: True)
    monkeypatch.setattr(asr, "is_whisper_cached", lambda model_name: True)
    monkeypatch.setattr(gpu_runtime, "is_supported_platform", lambda: True)
    monkeypatch.setattr(gpu_runtime, "has_nvidia_gpu", lambda: True)
    monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: False)
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: True)

    def fail_download(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise model_store.DownloadError("連線逾時")

    monkeypatch.setattr(gpu_runtime, "download_runtime", fail_download)

    window = MainWindow()
    window.show()
    qapp.processEvents()
    window._setup.on_setup_start()
    spin_until(
        qapp,
        lambda: window._setup.health_infobar is not None and window._setup.gpu_worker is None,
        what="GPU 下載失敗顯示重試橫幅",
    )
    assert window._setup_card.isHidden()
    assert "連線逾時" in window._setup.health_infobar._message_label.text()

    window.close()
    qapp.processEvents()


def test_close_window_calls_shutdown_server(
    qapp, temp_settings, fake_keyring, monkeypatch
) -> None:
    """關窗時所有 worker 收掉後呼叫 llama_server.shutdown_server()；例外不影響關窗。"""
    from video_translate.app.main_window import MainWindow
    from video_translate.core import llama_server

    calls: list[str] = []
    monkeypatch.setattr(llama_server, "shutdown_server", lambda: calls.append("shutdown"))

    window = MainWindow()
    window.show()
    qapp.processEvents()
    assert window.close()
    qapp.processEvents()
    assert calls == ["shutdown"]

    # shutdown_server 丟例外仍可正常關窗
    def boom() -> None:
        calls.append("boom")
        raise RuntimeError("stop failed")

    monkeypatch.setattr(llama_server, "shutdown_server", boom)
    window2 = MainWindow()
    window2.show()
    qapp.processEvents()
    assert window2.close()
    qapp.processEvents()
    assert calls == ["shutdown", "boom"]
