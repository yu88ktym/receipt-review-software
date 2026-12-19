"""機能ごとのサービス・バックグラウンド実行・画面の配線のテスト。"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
import requests
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication

from app.api.errors import ApiConnectionError
from app.api.mocks import MockApiClient
from app.features.duplicates.service import DuplicatesService, plan_unset
from app.features.finalization.final_edit_tab import TabFinalEdit
from app.features.finalization.journal_form import JournalForm
from app.features.finalization.service import (
    MODE_FINALIZE,
    MODE_REVISE,
    FinalizationService,
    confirm_mode,
    parse_total_amount,
)
from app.features.ingest.service import IngestService, split_supported, summarize
from app.features.ingest.upload_tab import TabUpload
from app.features.receipts.service import ReceiptsService
from app.shared.ui.tasks import ImmediateTaskRunner, TaskRunner


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


# -----------------------------------------------------------------------
# TaskRunner
# -----------------------------------------------------------------------

def _wait_until(app: QApplication, predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("timeout")
        app.processEvents()
        time.sleep(0.005)


def test_task_runner_runs_off_gui_thread_and_reports_on_gui_thread(qapp) -> None:
    runner = TaskRunner()
    release = threading.Event()
    worker_threads: list[int] = []
    results: list[tuple[object, bool]] = []
    busy: list[bool] = []
    runner.busy_changed.connect(busy.append)

    def work() -> str:
        worker_threads.append(threading.get_ident())
        release.wait(5)
        return "done"

    runner.submit(
        work,
        on_success=lambda value: results.append((value, QThread.currentThread() is qapp.thread())),
        label="テスト処理",
    )
    assert runner.is_busy
    assert runner.active_labels() == ["テスト処理"]
    release.set()
    _wait_until(qapp, lambda: not runner.is_busy)

    assert worker_threads and worker_threads[0] != threading.get_ident()
    assert results == [("done", True)]
    assert busy == [True, False]


def test_task_runner_delivers_errors(qapp) -> None:
    runner = TaskRunner()
    errors: list[BaseException] = []
    finished: list[bool] = []

    def work() -> None:
        raise ApiConnectionError("refused")

    runner.submit(work, on_error=errors.append, on_finished=lambda: finished.append(True))
    _wait_until(qapp, lambda: bool(finished))

    assert isinstance(errors[0], ApiConnectionError)


# -----------------------------------------------------------------------
# 確定・遡及修正
# -----------------------------------------------------------------------

@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("OCR_DONE", MODE_FINALIZE),
        ("INGESTED", MODE_FINALIZE),
        ("FINAL_UPDATED", MODE_REVISE),
        ("FINAL_UPDATED_CHILD", None),
        ("DROPPED", None),
        ("", None),
        (None, None),
    ],
)
def test_confirm_mode(status, expected) -> None:
    assert confirm_mode(status) == expected


def test_parse_total_amount() -> None:
    assert parse_total_amount(" 1200 ") == (1200, None)
    assert parse_total_amount("")[0] is None
    assert parse_total_amount("12.5")[1] == "合計金額は整数値を入力してください。"


class _RecordingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def finalize_receipt(self, image_id: str, body: dict) -> dict:
        self.calls.append(("POST", image_id))
        return {"ok": True, "image_id": image_id}

    def revise_final_receipt(self, image_id: str, body: dict) -> dict:
        self.calls.append(("PUT", image_id))
        return {"ok": True, "image_id": image_id}


class _Candidates:
    def __init__(self, *, fail: bool = False) -> None:
        self.remembered: list[tuple[str | None, str | None]] = []
        self._fail = fail

    def remember(self, *, store_name=None, payment_method=None) -> None:
        if self._fail:
            raise OSError("disk full")
        self.remembered.append((store_name, payment_method))

    def store_names(self) -> list[str]:
        return ["店A"]

    def payment_methods(self) -> list[str]:
        return ["現金"]


def test_finalization_service_routes_by_status_and_records_candidates() -> None:
    client = _RecordingClient()
    candidates = _Candidates()
    service = FinalizationService(client, candidates)
    body = {"store_name": "店A", "payment_method": "現金"}

    service.submit("R-1", "OCR_DONE", body)
    service.submit("R-2", "FINAL_UPDATED", body)

    assert client.calls == [("POST", "R-1"), ("PUT", "R-2")]
    assert candidates.remembered == [("店A", "現金"), ("店A", "現金")]
    with pytest.raises(ValueError):
        service.submit("R-3", "DROPPED", body)


def test_finalization_succeeds_even_if_candidate_save_fails() -> None:
    client = _RecordingClient()
    service = FinalizationService(client, _Candidates(fail=True))

    assert service.submit("R-1", "OCR_DONE", {"store_name": "店A"}) == {"ok": True, "image_id": "R-1"}


def test_journal_form_rebalances_single_lines_to_total(qapp) -> None:
    form = JournalForm()
    form.load({}, 1000, "現金")
    entry, error = form.entry(1000, "現金")
    assert error is None
    assert entry["debit_lines"][0]["amount"] == 1000

    form.set_target_total(1500, rebalance=True)

    entry, error = form.entry(1500, "現金")
    assert error is None
    assert form.totals() == (1500, 1500)


def test_journal_form_reports_unbalanced_entry(qapp) -> None:
    form = JournalForm()
    form.load({}, 1000, "現金")
    form.set_target_total(1500)  # 金額は調整しない

    _entry, error = form.entry(1500, "現金")

    assert error is not None


def test_final_edit_tab_submits_in_background_and_refreshes(qapp) -> None:
    client = MockApiClient()
    candidates = _Candidates()
    runner = ImmediateTaskRunner()
    tab = TabFinalEdit(
        service=ReceiptsService(client),
        finalization=FinalizationService(client, candidates),
        candidates=candidates,
        runner=runner,
    )
    assert client.list_calls == []  # 生成時には通信しない

    tab.load_data()
    target = next(i for i in tab._all_items if i["status"] == "OCR_DONE")
    tab._select(target["image_id"])
    assert tab.confirm_btn.isEnabled()
    assert tab.store_suggest.itemText(1) == "店A"

    refreshed: list[bool] = []
    tab.list_refresh_needed.connect(lambda: refreshed.append(True))
    tab._on_confirm()

    assert tab.msg_label.text() == "送信しました。"
    assert refreshed == [True]
    assert client.get_image(target["image_id"])["status"] == "FINAL_UPDATED"
    assert candidates.remembered
    assert tab.confirm_btn.text() == "遡及修正"


# -----------------------------------------------------------------------
# 重複
# -----------------------------------------------------------------------

def test_plan_unset_for_parent_child_and_unknown() -> None:
    parent_children = {"P": ["C1", "C2"]}
    child_parent = {"C1": "P", "C2": "P"}

    assert plan_unset("P", parent_children, child_parent) == [("C1", "P"), ("C2", "P")]
    assert plan_unset("C2", parent_children, child_parent) == [("C2", "P")]
    assert plan_unset("X", parent_children, child_parent) == []


def test_duplicates_service_unset_stops_on_failure() -> None:
    class _Client:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def unset_duplicate(self, image_id: str, parent_image_id: str) -> dict:
            self.calls.append((image_id, parent_image_id))
            if image_id == "C2":
                raise requests.HTTPError("409")
            return {"ok": True}

    client = _Client()
    with pytest.raises(requests.HTTPError):
        DuplicatesService(client).unset([("C1", "P"), ("C2", "P"), ("C3", "P")])
    assert client.calls == [("C1", "P"), ("C2", "P")]


# -----------------------------------------------------------------------
# 取り込み
# -----------------------------------------------------------------------

def _write(tmp_path: Path, name: str, data: bytes = b"\x89PNG data") -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def test_ingest_service_success_and_unique_upload_ids(tmp_path: Path) -> None:
    client = MockApiClient()
    service = IngestService(client)

    first = service.upload_file(_write(tmp_path, "a.png", b"one"))
    second = service.upload_file(_write(tmp_path, "b.JPG", b"two"))

    assert first.ok and second.ok
    assert first.upload_id != second.upload_id
    assert first.image_id is not None


def test_ingest_service_reports_unsupported_and_connection_errors(tmp_path: Path) -> None:
    class _Down:
        def ingest_image(self, image_bytes, upload_id, filename="upload.jpg"):
            raise ApiConnectionError("refused")

    unsupported = IngestService(MockApiClient()).upload_file(_write(tmp_path, "a.webp"))
    down = IngestService(_Down()).upload_file(_write(tmp_path, "a.pdf"))

    assert not unsupported.ok and "未対応のファイル形式" in (unsupported.error or "")
    assert not down.ok and "ローカルAPIに接続できません" in (down.error or "")


def test_split_supported_and_summary(tmp_path: Path) -> None:
    supported, rejected = split_supported(["a.jpg", "b.HEIC", "c.pdf", "d.webp"])
    assert supported == ["a.jpg", "c.pdf"]
    assert rejected == ["b.HEIC", "d.webp"]

    text = summarize([], rejected)
    assert text.splitlines()[0] == "送信完了: 成功 0 件、失敗 0 件"
    assert "  - b.HEIC" in text


def test_upload_tab_sends_each_file_and_emits_completed(qapp, tmp_path: Path) -> None:
    client = MockApiClient()
    tab = TabUpload(ingest=IngestService(client), runner=ImmediateTaskRunner())
    completed: list[bool] = []
    tab.upload_completed.connect(lambda: completed.append(True))
    before = client.list_images().total

    tab.set_selected_files([_write(tmp_path, "a.png", b"1"), _write(tmp_path, "b.pdf", b"2"), _write(tmp_path, "c.gif")])
    tab._on_send()

    assert client.list_images().total == before + 2
    assert tab.result_lbl.text().startswith("送信完了: 成功 2 件、失敗 0 件")
    assert "c.gif" in tab.result_lbl.text()
    assert completed == [True]
    assert not tab.send_btn.isEnabled()


# -----------------------------------------------------------------------
# MainWindow の配線
# -----------------------------------------------------------------------

def test_main_window_defers_network_until_start(qapp) -> None:
    from app.entrypoints.main_window import MainWindow

    client = MockApiClient()
    window = MainWindow(api_client=client, runner=ImmediateTaskRunner())
    try:
        assert client.list_calls == []

        window.start()

        assert client.list_calls
        assert "全 " in window._tab_list.page_label.text()
    finally:
        window.shutdown()
        window.deleteLater()
