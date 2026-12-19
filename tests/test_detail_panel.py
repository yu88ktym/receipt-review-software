from __future__ import annotations

import requests

from app.ui.detail_panel import _ReprocessOcrTask


class _SuccessClient:
    def __init__(self, result: dict) -> None:
        self._result = result
        self.fork_called = False

    def fork(self) -> _ForkedSuccessClient:
        self.fork_called = True
        return _ForkedSuccessClient(self._result)


class _ForkedSuccessClient:
    def __init__(self, result: dict) -> None:
        self._result = result

    def reprocess_ocr(self, image_id: str) -> dict:
        return {**self._result, "image_id": image_id}


class _ExceptionClient:
    def fork(self) -> _ExceptionClient:
        return self

    def reprocess_ocr(self, image_id: str) -> dict:
        raise RuntimeError(f"boom:{image_id}")


class _HttpErrorClient:
    def __init__(self) -> None:
        self._error = requests.HTTPError("bad request")
        self._error.response = _DummyResponse()

    def fork(self) -> _HttpErrorClient:
        return self

    def reprocess_ocr(self, image_id: str) -> dict:
        raise self._error


class _DummyResponse:
    def json(self) -> dict:
        return {
            "detail": {
                "code": "ror.original_missing",
                "message": "原本画像がありません。",
            }
        }


def test_reprocess_task_runs_with_forked_client() -> None:
    client = _SuccessClient(
        {
            "ok": True,
            "status": "OCR_DONE",
            "quality_level": "NO_PROBLEM",
            "ocr_failed": False,
        }
    )
    worker = _ReprocessOcrTask(client, "R-0001")
    succeeded: list[tuple[str, dict]] = []
    finished: list[str] = []

    worker.signals.succeeded.connect(lambda image_id, result: succeeded.append((image_id, result)))
    worker.signals.finished.connect(lambda image_id: finished.append(image_id))

    worker.run()

    assert client.fork_called is True
    assert succeeded == [
        (
            "R-0001",
            {
                "ok": True,
                "status": "OCR_DONE",
                "quality_level": "NO_PROBLEM",
                "ocr_failed": False,
                "image_id": "R-0001",
            },
        )
    ]
    assert finished == ["R-0001"]


def test_reprocess_task_emits_generic_error() -> None:
    worker = _ReprocessOcrTask(_ExceptionClient(), "R-0002")
    failed: list[tuple[str, tuple[str, str]]] = []
    finished: list[str] = []

    worker.signals.failed.connect(lambda image_id, error: failed.append((image_id, error)))
    worker.signals.finished.connect(lambda image_id: finished.append(image_id))

    worker.run()

    assert failed == [("R-0002", ("exception", "boom:R-0002"))]
    assert finished == ["R-0002"]


def test_reprocess_task_emits_http_error_detail() -> None:
    worker = _ReprocessOcrTask(_HttpErrorClient(), "R-0003")
    failed: list[tuple[str, tuple[str, str, str]]] = []

    worker.signals.failed.connect(lambda image_id, error: failed.append((image_id, error)))

    worker.run()

    assert failed == [
        (
            "R-0003",
            ("http", "ror.original_missing", "原本画像がありません。"),
        )
    ]
