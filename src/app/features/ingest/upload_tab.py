from __future__ import annotations

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QFileDialog, QProgressBar, QMessageBox, QGroupBox, QTableWidget,
    QTableWidgetItem, QHeaderView,
)
from PySide6.QtCore import Qt, Signal
from app.api.upload_media import UPLOAD_FILE_DIALOG_FILTER
from app.features.ingest.history import HistoryEntry
from app.features.ingest.service import UploadOutcome, split_supported, summarize
from app.shared.config import theme
from app.shared.ui.tasks import TaskRunner

HISTORY_HEADERS = ["受付番号", "ファイル名", "送信日時", "状態", "画像ID", "再送回数", "次回再送", "エラー"]


class TabUpload(QWidget):
    """画像アップロードタブ。複数の画像ファイルを選択して一括送信する。

    upload_completed シグナルは送信成功時に発火し、一覧タブのリフレッシュをトリガーする。
    """

    upload_completed = Signal()

    def __init__(self, ingest=None, runner: TaskRunner | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ingest = ingest
        self._runner = runner or TaskRunner(self)
        self._selected_files: list[str] = []
        self._queue: list[str] = []
        self._rejected: list[str] = []
        self._outcomes: list[UploadOutcome] = []
        self._history_seq = 0
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        root.setSpacing(theme.MARGIN)

        select_row = QHBoxLayout()
        self.select_btn = QPushButton("ファイルを選択")
        self.select_btn.setProperty("flat", "true")
        self.select_btn.clicked.connect(self._on_select)
        self.file_count_lbl = QLabel("ファイルが選択されていません")
        self.file_count_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        select_row.addWidget(self.select_btn)
        select_row.addWidget(self.file_count_lbl)
        select_row.addStretch()
        root.addLayout(select_row)

        self.send_btn = QPushButton("選択した画像を送信")
        self.send_btn.setEnabled(False)
        self.send_btn.clicked.connect(self._on_send)
        root.addWidget(self.send_btn)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.progress_bar)

        self.result_lbl = QLabel()
        self.result_lbl.setWordWrap(True)
        root.addWidget(self.result_lbl)

        root.addWidget(self._build_history_group(), stretch=1)

    def _build_history_group(self) -> QGroupBox:
        group = QGroupBox("送信履歴")
        layout = QVBoxLayout(group)
        layout.setSpacing(theme.MARGIN)

        toolbar = QHBoxLayout()
        note = QLabel("再送の実行はこの画面では行いません。再送の状況・結果は履歴に表示されます。")
        note.setWordWrap(True)
        toolbar.addWidget(note, stretch=1)
        self.history_refresh_btn = QPushButton("履歴を更新")
        self.history_refresh_btn.clicked.connect(self.load_history)
        toolbar.addWidget(self.history_refresh_btn)
        layout.addLayout(toolbar)

        self.history_table = QTableWidget(0, len(HISTORY_HEADERS))
        self.history_table.setHorizontalHeaderLabels(HISTORY_HEADERS)
        self.history_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.history_table.horizontalHeader().setStretchLastSection(True)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.history_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.history_table)

        self.history_status_lbl = QLabel()
        self.history_status_lbl.setWordWrap(True)
        layout.addWidget(self.history_status_lbl)
        return group

    def _on_select(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "画像・PDFを選択", "", UPLOAD_FILE_DIALOG_FILTER
        )
        self.set_selected_files(files)

    def set_selected_files(self, files: list[str]) -> None:
        self._selected_files = list(files)
        if files:
            self.file_count_lbl.setText(f"{len(files)} ファイル選択済み")
            self.send_btn.setEnabled(True)
        else:
            self.file_count_lbl.setText("ファイルが選択されていません")
            self.send_btn.setEnabled(False)

    def _on_send(self) -> None:
        """選択済みファイルを 1 件ずつバックグラウンドで送信する。"""
        if not self._selected_files or self._queue:
            return
        if self._ingest is None:
            QMessageBox.warning(self, "設定エラー", "ローカルAPIへの接続が設定されていません。")
            return

        self._queue, self._rejected = split_supported(self._selected_files)
        self._outcomes = []
        total = len(self._queue)

        self.send_btn.setEnabled(False)
        self.select_btn.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setMaximum(max(total, 1))
        self.progress_bar.setValue(0)
        self.result_lbl.clear()
        self._send_next()

    def _send_next(self) -> None:
        if not self._queue:
            self._finish()
            return
        path = self._queue[0]
        self._runner.submit(
            lambda: self._ingest.upload_file(path),
            on_success=self._on_file_done,
            on_error=lambda exc: self._on_file_done(
                UploadOutcome(filename=path, upload_id="", ok=False, error=str(exc))
            ),
            label="画像の送信",
        )

    def _on_file_done(self, outcome: UploadOutcome) -> None:
        self._outcomes.append(outcome)
        if self._queue:
            self._queue.pop(0)
        self.progress_bar.setValue(len(self._outcomes))
        self._send_next()

    def _finish(self) -> None:
        self.progress_bar.setVisible(False)
        self.select_btn.setEnabled(True)
        self.result_lbl.setText(summarize(self._outcomes, self._rejected))

        # 選択状態をリセット
        self.set_selected_files([])

        self.load_history()
        if any(o.ok for o in self._outcomes):
            self.upload_completed.emit()

    # ------------------------------------------------------------------
    # 送信履歴
    # ------------------------------------------------------------------

    def load_history(self) -> None:
        history = getattr(self._ingest, "history", None)
        if history is None:
            self.history_status_lbl.setText("送信履歴は記録されていません。")
            return
        self._history_seq += 1
        seq = self._history_seq
        self._runner.submit(
            history.list_entries,
            on_success=lambda entries: self._on_history_loaded(seq, entries),
            on_error=lambda exc: self._on_history_failed(seq, exc),
            label="送信履歴の読み込み",
        )

    def _on_history_loaded(self, seq: int, entries: list[HistoryEntry]) -> None:
        if seq != self._history_seq:
            return
        table = self.history_table
        table.setRowCount(0)
        for entry in entries:
            row = table.rowCount()
            table.insertRow(row)
            values = [
                str(entry.receipt_no),
                entry.filename or "—",
                entry.sent_at,
                entry.send_status,
                entry.image_id or "—",
                str(entry.retry_count),
                entry.next_retry_at or "—",
                entry.error or "",
            ]
            for col, value in enumerate(values):
                table.setItem(row, col, QTableWidgetItem(value))
        self.history_status_lbl.setText(f"{len(entries)} 件")

    def _on_history_failed(self, seq: int, exc: BaseException) -> None:
        if seq != self._history_seq:
            return
        self.history_status_lbl.setText(f"送信履歴を読み込めませんでした。{exc}")
