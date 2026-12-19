from __future__ import annotations

import pytest
import requests
from PySide6.QtWidgets import QApplication

import app.features.receipts.detail_panel as detail_mod
from app.api.errors import ApiConnectionError
from app.api.mocks import MockApiClient
from app.features.receipts.detail_panel import DetailPanel, reprocess_error_text
from app.features.receipts.service import ReceiptsService
from app.shared.ui.tasks import ImmediateTaskRunner


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _http_error(code: str, message: str) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = 409
    response._content = ('{"detail": {"code": "%s", "message": "%s"}}' % (code, message)).encode("utf-8")
    return requests.HTTPError("conflict", response=response)


class _ReprocessService:
    """DetailPanel が利用するサービスの最小ダブル。"""

    def __init__(self, *, result: dict | None = None, error: Exception | None = None) -> None:
        self._result = result
        self._error = error
        self.calls: list[str] = []

    def reprocess_ocr(self, image_id: str) -> dict:
        self.calls.append(image_id)
        if self._error is not None:
            raise self._error
        return {**(self._result or {}), "image_id": image_id}

    def get_image_file(self, image_id: str, variant: str = "thumb") -> bytes:
        return b""


@pytest.fixture
def warnings(monkeypatch) -> list[tuple[str, str]]:
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(DetailPanel, "_warn", lambda self, title, text: shown.append((title, text)))
    monkeypatch.setattr(detail_mod.QMessageBox, "information", lambda *args, **kwargs: None)
    return shown


def test_reprocess_success_updates_fields_and_requests_refresh(qapp, warnings) -> None:
    service = _ReprocessService(result={"ok": True, "status": "OCR_DONE", "quality_level": "NO_PROBLEM", "ocr_failed": False})
    panel = DetailPanel(service=service, runner=ImmediateTaskRunner())
    panel.load({"image_id": "R-0001", "status": "INGESTED"})
    refreshed: list[bool] = []
    completed: list[str] = []
    panel.list_refresh_needed.connect(lambda: refreshed.append(True))
    panel.reprocess_completed.connect(completed.append)

    panel._on_reprocess_ocr()

    assert service.calls == ["R-0001"]
    assert panel.fields["status"].text() == "OCR_DONE"
    assert panel.fields["ocr_failed"].text() == "いいえ"
    assert refreshed == [True]
    assert completed == ["R-0001"]
    assert warnings == []
    assert panel.reprocess_ocr_btn.isEnabled()


def test_reprocess_http_error_shows_mapped_message(qapp, warnings) -> None:
    service = _ReprocessService(error=_http_error("ror.original_missing", "原本画像がありません。"))
    panel = DetailPanel(service=service, runner=ImmediateTaskRunner())
    panel.load({"image_id": "R-0003", "status": "INGESTED"})

    panel._on_reprocess_ocr()

    assert warnings == [("再OCRエラー", "原本画像が存在しないため再OCRできません。")]
    assert panel.reprocess_ocr_btn.text() == "再OCR"


def test_reprocess_error_text_variants() -> None:
    assert reprocess_error_text(_http_error("x.unknown", "想定外")) == "再OCR処理に失敗しました。\n[x.unknown] 想定外"
    assert reprocess_error_text(RuntimeError("boom")) == "再OCR処理に失敗しました。\nboom"
    assert "ローカルAPIに接続できません" in reprocess_error_text(ApiConnectionError("refused"))


def test_reload_failure_keeps_current_values_and_shows_status(qapp) -> None:
    class _FailingService(_ReprocessService):
        def get_receipt(self, image_id: str, *, force_refresh: bool = False):
            raise ApiConnectionError("refused")

    panel = DetailPanel(service=_FailingService(), runner=ImmediateTaskRunner())
    panel.load({"image_id": "R-0001", "status": "OCR_DONE"})
    panel.show()

    panel.reload()

    assert panel.fields["status"].text() == "OCR_DONE"
    assert "最新の情報を取得できませんでした" in panel.status_label.text()
    assert not panel.status_label.isHidden()
    panel.close()


def test_trash_and_restore_go_through_service(qapp, warnings) -> None:
    client = MockApiClient()
    service = ReceiptsService(client)
    image_id = client.list_images().items[0]["image_id"]
    panel = DetailPanel(service=service, runner=ImmediateTaskRunner())
    panel.load(client.get_image(image_id))

    panel._on_move_to_trash()
    assert client.get_image(image_id)["status"] == "DROPPED"
    assert panel.restore_btn.isVisibleTo(panel)
    assert not panel.trash_btn.isVisibleTo(panel)

    panel._on_restore()
    assert client.get_image(image_id)["status"] != "DROPPED"
    assert panel.trash_btn.isVisibleTo(panel)
    assert warnings == []
