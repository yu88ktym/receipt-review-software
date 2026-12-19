"""通信などの待ち時間がある処理を GUI スレッド外で実行する仕組み。

Widget は ``runner.submit(fn, on_success=..., on_error=...)`` で処理を依頼し、
結果は GUI スレッドのコールバックで受け取る。終了時の確認に使えるよう、
実行中の処理のラベルを保持する。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class _TaskSignals(QObject):
    succeeded = Signal(object)
    failed = Signal(object)
    finished = Signal()


class _Task(QRunnable):
    def __init__(self, fn: Callable[[], Any]) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self._fn = fn
        # GUI スレッドで生成するため、シグナルは GUI スレッドへキュー経由で届く
        self.signals = _TaskSignals()

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:  # noqa: BLE001 - 例外は必ず GUI 側へ渡す
            self.signals.failed.emit(exc)
        else:
            self.signals.succeeded.emit(result)
        finally:
            self.signals.finished.emit()


class TaskRunner(QObject):
    """QThreadPool で関数を実行し、結果を GUI スレッドのコールバックへ返す。"""

    busy_changed = Signal(bool)

    def __init__(self, parent: QObject | None = None, *, pool: QThreadPool | None = None) -> None:
        super().__init__(parent)
        self._pool = pool or QThreadPool.globalInstance()
        self._active: dict[int, tuple[_Task, str]] = {}
        self._next_id = 0

    def submit(
        self,
        fn: Callable[[], Any],
        *,
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        on_finished: Callable[[], None] | None = None,
        label: str = "",
    ) -> None:
        task = _Task(fn)
        task_id = self._next_id
        self._next_id += 1
        if on_success is not None:
            task.signals.succeeded.connect(on_success)
        if on_error is not None:
            task.signals.failed.connect(on_error)
        task.signals.finished.connect(lambda: self._on_finished(task_id, on_finished))
        was_busy = self.is_busy
        self._active[task_id] = (task, label)
        if not was_busy:
            self.busy_changed.emit(True)
        self._pool.start(task)

    def _on_finished(self, task_id: int, callback: Callable[[], None] | None) -> None:
        self._active.pop(task_id, None)
        try:
            if callback is not None:
                callback()
        finally:
            if not self._active:
                self.busy_changed.emit(False)

    @property
    def is_busy(self) -> bool:
        return bool(self._active)

    def active_labels(self) -> list[str]:
        return [label for _task, label in self._active.values() if label]

    def wait(self, msecs: int = -1) -> bool:
        """スレッドプールの処理完了を待つ（終了処理用）。"""
        return self._pool.waitForDone(msecs)


class ImmediateTaskRunner(TaskRunner):
    """呼び出したスレッドでそのまま実行する。テストや同期実行が必要な場面用。"""

    def submit(
        self,
        fn: Callable[[], Any],
        *,
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        on_finished: Callable[[], None] | None = None,
        label: str = "",
    ) -> None:
        try:
            try:
                result = fn()
            except Exception as exc:
                if on_error is None:
                    raise
                on_error(exc)
            else:
                if on_success is not None:
                    on_success(result)
        finally:
            if on_finished is not None:
                on_finished()

    def wait(self, msecs: int = -1) -> bool:
        return True
