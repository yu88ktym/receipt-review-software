"""CSV エクスポートタブ。作成はバックグラウンドで行い、保存は利用者が選んだ場所へ書く。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.api.errors import describe_api_error
from app.features.export.service import CSV_HEADERS, ExportService, to_csv_bytes
from app.shared.config import theme
from app.shared.ui.tasks import TaskRunner

_PREVIEW_LABELS = {
    "receipt_id": "レシートID",
    "upload_at": "アップロード日時",
    "purchase_date": "購入日時",
    "total_amount": "合計金額",
    "store_name": "店名",
    "payment_method": "支払方法",
    "status": "ステータス",
}


class TabExportCsv(QWidget):
    def __init__(
        self,
        export: ExportService | None = None,
        runner: TaskRunner | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._export = export
        self._runner = runner or TaskRunner(self)
        self._rows: list[dict[str, str]] | None = None
        self._seq = 0
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        root.setSpacing(theme.MARGIN)

        desc_lbl = QLabel("CSVエクスポート（FINAL_UPDATEDのみ・重複除外・全件）")
        desc_lbl.setProperty("heading", "true")
        root.addWidget(desc_lbl)

        col_desc = QLabel("出力列: " + ", ".join(CSV_HEADERS) + "（BOM付きUTF-8）")
        col_desc.setWordWrap(True)
        root.addWidget(col_desc)

        self.create_btn = QPushButton("CSVを作成する")
        self.create_btn.clicked.connect(self.create)
        root.addWidget(self.create_btn)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        root.addWidget(QLabel("プレビュー"))
        self.preview_table = QTableWidget(0, len(CSV_HEADERS))
        self.preview_table.setHorizontalHeaderLabels([_PREVIEW_LABELS[h] for h in CSV_HEADERS])
        self.preview_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.preview_table.verticalHeader().setVisible(False)
        self.preview_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.preview_table.setAlternatingRowColors(True)
        root.addWidget(self.preview_table)

        self.download_btn = QPushButton("CSVを保存")
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self._on_download)
        root.addWidget(self.download_btn)

    # ------------------------------------------------------------------
    # 作成
    # ------------------------------------------------------------------

    def create(self) -> None:
        if self._export is None:
            self._show_status("ローカルAPIへの接続が設定されていません。", error=True)
            return
        self._seq += 1
        seq = self._seq
        self.create_btn.setEnabled(False)
        self._show_status("一覧を全件取得しています…")
        self._runner.submit(
            self._export.collect_rows,
            on_success=lambda rows: self._on_rows(seq, rows),
            on_error=lambda exc: self._on_failed(seq, exc),
            on_finished=lambda: self.create_btn.setEnabled(True),
            label="CSVの作成",
        )

    def _on_rows(self, seq: int, rows: list[dict[str, str]]) -> None:
        if seq != self._seq:
            return
        self._rows = rows
        self._populate_preview(rows)
        self.download_btn.setEnabled(True)
        self._show_status(f"{len(rows)} 件を出力できます。" if rows else "出力対象は 0 件です（見出し行のみのCSVになります）。")

    def _on_failed(self, seq: int, exc: BaseException) -> None:
        if seq != self._seq:
            return
        # 失敗時は前回の結果を出力させない（不完全なCSVを防ぐ）
        self._rows = None
        self.preview_table.setRowCount(0)
        self.download_btn.setEnabled(False)
        self._show_status(f"CSVを作成できませんでした。{describe_api_error(exc)}", error=True)

    def _populate_preview(self, rows: list[dict[str, str]]) -> None:
        self.preview_table.setRowCount(0)
        for row_data in rows:
            row = self.preview_table.rowCount()
            self.preview_table.insertRow(row)
            for col, key in enumerate(CSV_HEADERS):
                item = QTableWidgetItem(row_data.get(key, ""))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.preview_table.setItem(row, col, item)

    # ------------------------------------------------------------------
    # 保存
    # ------------------------------------------------------------------

    def _on_download(self) -> None:
        if self._rows is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "CSVを保存", "export.csv", "CSV Files (*.csv)")
        if path:
            self.save_to(Path(path))

    def save_to(self, path: Path) -> bool:
        if self._rows is None:
            return False
        try:
            path.write_bytes(to_csv_bytes(self._rows))
        except OSError as exc:
            self._show_status(f"保存できませんでした。{exc}", error=True)
            return False
        self._show_status(f"{len(self._rows)} 件を保存しました: {path}")
        return True

    def _show_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: #D32F2F;" if error else "")
