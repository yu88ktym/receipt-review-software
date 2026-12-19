from __future__ import annotations

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QFileDialog, QProgressBar, QMessageBox,
)
from PySide6.QtCore import Qt, Signal
from app.api.upload_media import UPLOAD_FILE_DIALOG_FILTER
from app.features.ingest.service import UploadOutcome, split_supported, summarize
from app.shared.config import theme
from app.shared.ui.tasks import TaskRunner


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

        root.addStretch()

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

        if any(o.ok for o in self._outcomes):
            self.upload_completed.emit()
