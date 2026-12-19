from __future__ import annotations

import requests
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QFrame, QSizePolicy, QMessageBox,
)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from app.api.errors import describe_api_error, extract_api_error_detail
from app.shared.config import theme
from app.shared.ui.formatters import (
    format_amount,
    format_display_date,
    resolve_trash_button_mode,
)
from app.shared.ui.image_viewer import ImageViewer
from app.shared.ui.tasks import TaskRunner


class DetailPanel(QWidget):
    """詳細パネル。選択されたレシートの詳細情報・画像・操作ボタンを表示する。"""

    closed = Signal()
    trash_requested = Signal(str)    # image_id
    restore_requested = Signal(str)  # image_id
    list_refresh_needed = Signal()
    reprocess_completed = Signal(str)

    def __init__(self, service=None, runner: TaskRunner | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._current_image_id: str | None = None
        self._service = service
        self._runner = runner or TaskRunner(self)
        self._image_viewers: list[ImageViewer] = []
        self._pending_reprocess_ids: set[str] = set()
        self._busy_action = False
        self._image_seq = 0
        self._reload_seq = 0
        self._thumb_pixmap: QPixmap | None = None
        self._build_ui()
        self.closed.connect(self._close_image_viewers)

    @property
    def current_image_id(self) -> str | None:
        return self._current_image_id

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        layout.setSpacing(theme.MARGIN)

        # ヘッダー行（タイトル + 閉じるボタン）
        header_row = QHBoxLayout()
        title_lbl = QLabel("詳細")
        title_lbl.setProperty("heading", "true")
        header_row.addWidget(title_lbl)
        header_row.addStretch()
        self.close_btn = QPushButton("× 閉じる")
        self.close_btn.setProperty("flat", "true")
        self.close_btn.clicked.connect(self.closed.emit)
        header_row.addWidget(self.close_btn)
        layout.addLayout(header_row)

        layout.addWidget(_divider())

        # 基本情報フィールド
        self.fields: dict[str, QLabel] = {}
        field_defs = [
            ("image_id", "レシートID"),
            ("created_at", "アップロード日"),
            ("purchased_at", "購入日"),
            ("total_amount", "合計金額"),
            ("store_name", "店名"),
            ("payment_method", "支払方法"),
            ("status", "ステータス"),
            ("quality_level", "品質レベル"),
            ("integrity_status", "整合性ステータス"),
            ("ocr_failed", "OCR失敗"),
        ]
        for key, label_text in field_defs:
            row = QHBoxLayout()
            lbl = QLabel(f"{label_text}：")
            lbl.setFixedWidth(120)
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            value_lbl = QLabel("—")
            value_lbl.setWordWrap(True)
            value_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            row.addWidget(lbl)
            row.addWidget(value_lbl)
            layout.addLayout(row)
            self.fields[key] = value_lbl

        layout.addWidget(_divider())

        # 画像表示エリア
        img_heading = QLabel("画像")
        img_heading.setProperty("heading", "true")
        layout.addWidget(img_heading)

        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.image_label.setMinimumHeight(50)
        self.image_label.setStyleSheet(f"border: 1px solid {theme.COLOR_DIVIDER}; background: #F5F5F5;")
        self.image_label.setText("画像なし")
        layout.addWidget(self.image_label)

        self.original_btn = QPushButton("原本を表示")
        self.original_btn.setProperty("flat", "true")
        self.original_btn.clicked.connect(self._on_show_original)
        layout.addWidget(self.original_btn)

        layout.addWidget(_divider())

        ocr_heading = QLabel("OCR操作")
        layout.addWidget(ocr_heading)

        self.reprocess_ocr_btn = QPushButton("再OCR")
        self.reprocess_ocr_btn.clicked.connect(self._on_reprocess_ocr)
        layout.addWidget(self.reprocess_ocr_btn)

        layout.addWidget(_divider())

        # ゴミ箱操作
        trash_heading = QLabel("ゴミ箱操作")
        layout.addWidget(trash_heading)

        trash_row = QHBoxLayout()

        # ステータスに応じて一方のみ表示する（load() で切り替え）
        self.trash_btn = QPushButton("🗑️ ゴミ箱へ移動")
        self.trash_btn.setProperty("danger", "true")
        self.trash_btn.clicked.connect(self._on_move_to_trash)
        self.restore_btn = QPushButton("復元")
        self.restore_btn.setProperty("flat", "true")
        self.restore_btn.clicked.connect(self._on_restore)
        trash_row.addWidget(self.trash_btn)
        trash_row.addWidget(self.restore_btn)
        layout.addLayout(trash_row)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #D32F2F; font-size: 9pt;")
        self.status_label.setVisible(False)
        layout.addWidget(self.status_label)

        layout.addStretch()

        scroll.setWidget(container)
        root.addWidget(scroll)

    # ------------------------------------------------------------------
    # 公開インターフェース
    # ------------------------------------------------------------------

    def load(self, data: dict) -> None:
        """
        ImageMeta（dict）を受け取り詳細パネルを更新する。
        フラット・ネスト両形式に対応する。
        """
        final: dict = data.get("final_receipt") or {}
        ocr: dict = data.get("ocr_receipt_info") or {}

        # image_id / created_at はトップレベル
        self._current_image_id = str(data.get("image_id", ""))
        self._set_status_text("")
        self.fields["image_id"].setText(self._current_image_id or "—")
        self.fields["created_at"].setText(format_display_date(data.get("created_at")))

        # 購入情報は final_receipt → ocr_receipt_info の順で参照
        self.fields["purchased_at"].setText(
            format_display_date(final.get("purchased_at") or ocr.get("purchased_at"))
        )
        total = (
            final["total_amount"] if "total_amount" in final and final["total_amount"] is not None
            else ocr.get("total_amount")
        )
        self.fields["total_amount"].setText(format_amount(total))
        self.fields["store_name"].setText(
            str(final.get("store_name") or ocr.get("store_name") or "—")
        )
        self.fields["payment_method"].setText(
            str(final.get("payment_method") or ocr.get("payment_method") or "—")
        )

        status = str(data.get("status") or "")
        self.fields["status"].setText(status or "—")
        self.fields["quality_level"].setText(str(data.get("quality_level", "—")))
        self.fields["integrity_status"].setText(str(data.get("integrity_status", "—")))
        self.fields["ocr_failed"].setText(_format_bool(data.get("ocr_failed")))

        # ゴミ箱/復元ボタンをステータスに応じて切り替え
        mode = resolve_trash_button_mode(status)
        self.trash_btn.setVisible(mode == "trash")
        self.restore_btn.setVisible(mode == "restore")
        self._update_reprocess_button_state(status)

        # サムネイルを読み込む
        self._load_image("thumb")

    # ------------------------------------------------------------------
    # ボタンハンドラ
    # ------------------------------------------------------------------

    def reload(self) -> None:
        """現在表示中の画像データをAPIから再取得して詳細パネルを更新する。"""
        if self._current_image_id is None or not self.isVisible() or self._service is None:
            return
        image_id = self._current_image_id
        self._reload_seq += 1
        seq = self._reload_seq
        self._runner.submit(
            lambda: self._service.get_receipt(image_id, force_refresh=True),
            on_success=lambda data: self._on_reloaded(seq, image_id, data),
            on_error=lambda exc: self._on_reload_failed(seq, image_id, exc),
            label="詳細の再取得",
        )

    def _on_reloaded(self, seq: int, image_id: str, data) -> None:
        if seq != self._reload_seq or self._current_image_id != image_id:
            return
        if data is None:
            self._set_status_text("このレシートは一覧に見つかりませんでした。")
            return
        self.load(data)

    def _on_reload_failed(self, seq: int, image_id: str, exc: BaseException) -> None:
        if seq != self._reload_seq or self._current_image_id != image_id:
            return
        # 通信失敗時は直前の表示を残し、最新でないことを示す
        self._set_status_text(f"最新の情報を取得できませんでした。{describe_api_error(exc)}")

    def _load_image(self, variant: str) -> None:
        """指定バリアントの画像をバックグラウンドで取得して image_label に表示する。"""
        self._image_seq += 1
        seq = self._image_seq
        image_id = self._current_image_id
        if not image_id or self._service is None:
            self._show_image_text("画像なし")
            return
        self._show_image_text("読み込み中…")
        self._runner.submit(
            lambda: self._service.get_image_file(image_id, variant),
            on_success=lambda data: self._on_image_loaded(seq, data),
            on_error=lambda _exc: self._on_image_loaded(seq, None),
            label="画像の取得",
        )

    def _on_image_loaded(self, seq: int, image_bytes: bytes | None) -> None:
        if seq != self._image_seq:
            return
        pixmap = QPixmap()
        if image_bytes:
            pixmap.loadFromData(image_bytes)
        if pixmap.isNull():
            self._show_image_text("画像が見つかりません。")
            return
        self.image_label.setText("")
        self._thumb_pixmap = pixmap
        self._apply_thumb_pixmap()

    def _show_image_text(self, text: str) -> None:
        self._thumb_pixmap = None
        self.image_label.setPixmap(QPixmap())
        self.image_label.setText(text)

    def _apply_thumb_pixmap(self) -> None:
        """保存済みサムネイルを現在のラベル幅に合わせて再描画する。"""
        if self._thumb_pixmap is None or self._thumb_pixmap.isNull():
            return
        available_width = self.image_label.width()
        if available_width > 0:
            scaled = self._thumb_pixmap.scaledToWidth(
                available_width,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.image_label.setFixedHeight(scaled.height())
            self.image_label.setPixmap(scaled)
        else:
            self.image_label.setPixmap(self._thumb_pixmap)

    def resizeEvent(self, event) -> None:
        """パネルサイズ変更時にサムネイルを再スケールする。"""
        super().resizeEvent(event)
        self._apply_thumb_pixmap()

    def _on_show_original(self) -> None:
        """原本画像を新しい別ウィンドウで表示する。"""
        if self._current_image_id is None or self._service is None:
            return
        image_id = self._current_image_id
        self.original_btn.setEnabled(False)
        self._runner.submit(
            lambda: self._service.get_image_file(image_id, "original"),
            on_success=lambda data: self._open_viewer(image_id, data),
            on_error=lambda exc: self._warn("画像取得エラー", f"画像の取得に失敗しました。\n{describe_api_error(exc)}"),
            on_finished=lambda: self.original_btn.setEnabled(True),
            label="原本画像の取得",
        )

    def _open_viewer(self, image_id: str, image_bytes: bytes) -> None:
        viewer = ImageViewer(image_id=image_id)
        viewer.load_image(image_bytes)
        viewer.viewer_closed.connect(self._on_viewer_closed)
        self._image_viewers.append(viewer)
        viewer.show()
        viewer.raise_()
        viewer.activateWindow()

    def _on_reprocess_ocr(self) -> None:
        """現在の画像に対して再OCRをバックグラウンドで実行する。"""
        if self._current_image_id is None or self._service is None:
            return
        image_id = self._current_image_id
        if image_id in self._pending_reprocess_ids:
            return
        self._pending_reprocess_ids.add(image_id)
        self._update_reprocess_button_state()
        self._runner.submit(
            lambda: self._service.reprocess_ocr(image_id),
            on_success=lambda result: self._on_reprocess_ocr_succeeded(image_id, result),
            on_error=lambda exc: self._warn("再OCRエラー", reprocess_error_text(exc)),
            on_finished=lambda: self._on_reprocess_ocr_finished(image_id),
            label=f"再OCR（{image_id}）",
        )

    def _on_reprocess_ocr_succeeded(self, image_id: str, result: object) -> None:
        result_data = result if isinstance(result, dict) else {}
        if self._current_image_id == image_id:
            self.fields["status"].setText(str(result_data.get("status") or "—"))
            self.fields["quality_level"].setText(str(result_data.get("quality_level") or "—"))
            self.fields["ocr_failed"].setText(_format_bool(result_data.get("ocr_failed")))
        self.list_refresh_needed.emit()
        self.reprocess_completed.emit(image_id)

        if self._current_image_id == image_id and result_data.get("ocr_failed"):
            QMessageBox.information(self, "再OCR", "再OCRは完了しましたが、OCR結果は失敗扱いです。")

    def _on_reprocess_ocr_finished(self, image_id: str) -> None:
        self._pending_reprocess_ids.discard(image_id)
        if self._current_image_id == image_id:
            self._update_reprocess_button_state()

    def _on_viewer_closed(self, viewer: ImageViewer) -> None:
        """ビューアが閉じられたときにリストから除去する。"""
        try:
            self._image_viewers.remove(viewer)
        except ValueError:
            pass

    def _close_image_viewers(self) -> None:
        """すべての ImageViewer ウィンドウを閉じる。"""
        for viewer in list(self._image_viewers):
            viewer.close()
        self._image_viewers.clear()

    def close_image_viewer(self) -> None:
        """外部から ImageViewer ウィンドウを閉じる（main_window から呼び出す用）。"""
        self._close_image_viewers()

    def _on_move_to_trash(self) -> None:
        """ゴミ箱へ移動し、一覧の更新を要求する。"""
        self._run_dustbox_action(
            lambda image_id: self._service.move_to_dustbox(image_id),
            new_status="DROPPED",
            error_text="ゴミ箱への移動に失敗しました。",
        )

    def _on_restore(self) -> None:
        """ゴミ箱から復元し、一覧の更新を要求する。"""
        # 復元後の正確なステータスは一覧の再取得で反映される
        self._run_dustbox_action(
            lambda image_id: self._service.restore_from_dustbox(image_id),
            new_status="INGESTED",
            error_text="復元に失敗しました。",
        )

    def _run_dustbox_action(self, call, *, new_status: str, error_text: str) -> None:
        if self._current_image_id is None or self._service is None or self._busy_action:
            return
        image_id = self._current_image_id
        self._set_action_busy(True)
        self._runner.submit(
            lambda: call(image_id),
            on_success=lambda _result: self._on_dustbox_done(image_id, new_status),
            on_error=lambda exc: self._warn("通信エラー", f"{error_text}\n{describe_api_error(exc)}"),
            on_finished=lambda: self._set_action_busy(False),
            label="ゴミ箱操作",
        )

    def _on_dustbox_done(self, image_id: str, new_status: str) -> None:
        if self._current_image_id == image_id:
            self.fields["status"].setText(new_status)
            mode = resolve_trash_button_mode(new_status)
            self.trash_btn.setVisible(mode == "trash")
            self.restore_btn.setVisible(mode == "restore")
            self._update_reprocess_button_state(new_status)
        self.list_refresh_needed.emit()

    def _set_action_busy(self, busy: bool) -> None:
        self._busy_action = busy
        self.trash_btn.setEnabled(not busy)
        self.restore_btn.setEnabled(not busy)

    def _set_status_text(self, text: str) -> None:
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))

    def _warn(self, title: str, text: str) -> None:
        QMessageBox.warning(self, title, text)

    def _update_reprocess_button_state(self, status: str | None = None) -> None:
        image_id = self._current_image_id
        pending = bool(image_id) and image_id in self._pending_reprocess_ids
        current_status = status if status is not None else self.fields["status"].text()
        can_reprocess = bool(image_id) and current_status != "DROPPED" and not pending
        self.reprocess_ocr_btn.setText("再OCR中..." if pending else "再OCR")
        self.reprocess_ocr_btn.setEnabled(can_reprocess)


def _divider() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFrameShadow(QFrame.Shadow.Sunken)
    return line


def _format_bool(value: object) -> str:
    if value is True:
        return "はい"
    if value is False:
        return "いいえ"
    return "—"


def reprocess_error_text(exc: BaseException) -> str:
    """再OCRの失敗を利用者向けの文言へ変換する。"""
    if isinstance(exc, requests.HTTPError):
        code, message, _details = extract_api_error_detail(exc)
        return _reprocess_error_message(str(code), str(message))
    return f"再OCR処理に失敗しました。\n{describe_api_error(exc)}"


def _reprocess_error_message(code: str, fallback: str) -> str:
    messages = {
        "unauthorized": "認証に失敗しました。",
        "ror.image_missing": "対象レシートが見つかりません。",
        "ror.already_dropped": "ゴミ箱に移動済みのため再OCRできません。",
        "ror.original_missing": "原本画像が存在しないため再OCRできません。",
        "internal_error": "再OCR処理に失敗しました。",
    }
    return messages.get(code, f"再OCR処理に失敗しました。\n[{code}] {fallback}")
