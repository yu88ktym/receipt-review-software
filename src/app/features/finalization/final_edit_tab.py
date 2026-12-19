"""確定値編集タブ。一覧から選んだレシートの確定値・仕訳を編集して送信する。"""
from __future__ import annotations

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDateEdit, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPushButton, QStackedWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.api.errors import describe_api_error
from app.features.finalization.journal import build_journal_entry, parse_int
from app.features.finalization.journal_form import JournalForm
from app.features.finalization.service import (
    MODE_REVISE,
    build_final_body,
    confirm_mode,
    parse_total_amount,
)
from app.shared.config import theme
from app.shared.config.settings_io import load_settings
from app.shared.config.status_colors import apply_row_colors
from app.shared.models.types import ImageMeta
from app.shared.ui.dup_roles import build_dup_maps, dup_role_key, dup_role_label
from app.shared.ui.formatters import format_display_date, image_meta_to_row
from app.shared.ui.tasks import TaskRunner
from app.shared.ui.widgets.tile_view import TileView

__all__ = ["TabFinalEdit", "build_journal_entry"]

_HEADERS = ["レシートID", "アップロード日", "購入日", "合計金額", "店名", "支払方法", "ステータス", "親子", "操作"]

# ステータス値が格納される列インデックス
_STATUS_COL = 6
_DUP_COL = 7
_ACTION_COL = 8
_PLACEHOLDER = "候補から選択"


class TabFinalEdit(QWidget):
    detail_requested = Signal(dict)
    list_refresh_needed = Signal()
    view_mode_changed = Signal(bool)  # True = タイル表示, False = テキスト表示

    def __init__(
        self,
        service=None,
        finalization=None,
        candidates=None,
        runner: TaskRunner | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._finalization = finalization
        self._candidates = candidates
        self._runner = runner or TaskRunner(self)
        self._tile_mode = False
        self._all_items: list[ImageMeta] = []
        self._filters: dict = {}
        self._current_item: ImageMeta | None = None
        self._child_to_parent: dict[str, str] = {}
        self._parent_to_children: dict[str, list[str]] = {}
        self._load_seq = 0
        self._submitting = False
        self._build_ui()
        self.refresh_candidates()
        self._update_confirm_btn(None)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        root.setSpacing(theme.MARGIN)

        # ツールバー（切り替えボタン + 更新ボタン）
        toolbar = QHBoxLayout()
        self.view_toggle_btn = QPushButton("サムネイル表示")
        self.view_toggle_btn.setProperty("flat", "true")
        self.view_toggle_btn.clicked.connect(self._toggle_view)
        toolbar.addWidget(self.view_toggle_btn)
        toolbar.addStretch()
        self.refresh_btn = QPushButton("更新")
        self.refresh_btn.clicked.connect(self.refresh)
        toolbar.addWidget(self.refresh_btn)
        root.addLayout(toolbar)

        # スタック（テキスト / サムネイル）
        self._stacked = QStackedWidget()

        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(_DUP_COL, QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(_ACTION_COL, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(_DUP_COL, 90)
        self.table.setColumnWidth(_ACTION_COL, 80)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(False)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSortIndicatorShown(True)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self._stacked.addWidget(self.table)

        # タイルビュー（インデックス 1）
        self.tile_view = TileView()
        self.tile_view.item_clicked.connect(self._on_tile_clicked)
        self._stacked.addWidget(self.tile_view)

        root.addWidget(self._stacked)


        # 入力フォーム
        form_group = QGroupBox("確定値を編集")
        form_layout = QFormLayout(form_group)
        form_layout.setSpacing(theme.MARGIN)

        self.edit_purchase_date = QDateEdit()
        self.edit_purchase_date.setDisplayFormat("yyyy-MM-dd")
        self.edit_purchase_date.setCalendarPopup(True)
        self.edit_purchase_date.setDate(QDate.currentDate())
        form_layout.addRow("購入日", self.edit_purchase_date)

        self.edit_total = QLineEdit()
        self.edit_total.setPlaceholderText("合計金額（数値）")
        self.edit_total.textEdited.connect(self._on_total_amount_edited)
        self.edit_total.textChanged.connect(self._on_total_amount_changed)
        form_layout.addRow("合計金額", self.edit_total)

        store_row = QHBoxLayout()
        self.edit_store = QLineEdit()
        self.edit_store.setPlaceholderText("店名")
        self.store_suggest = QComboBox()
        self.store_suggest.currentTextChanged.connect(
            lambda t: self.edit_store.setText(t) if t and t != _PLACEHOLDER else None
        )
        store_row.addWidget(self.edit_store)
        store_row.addWidget(self.store_suggest)
        form_layout.addRow("店名", store_row)

        payment_row = QHBoxLayout()
        self.edit_payment = QLineEdit()
        self.edit_payment.setPlaceholderText("支払方法")
        self.edit_payment.textChanged.connect(self._on_payment_changed)
        self.payment_suggest = QComboBox()
        self.payment_suggest.currentTextChanged.connect(
            lambda t: self.edit_payment.setText(t) if t and t != _PLACEHOLDER else None
        )
        payment_row.addWidget(self.edit_payment)
        payment_row.addWidget(self.payment_suggest)
        form_layout.addRow("支払方法", payment_row)

        self.journal_form = JournalForm()
        self.journal_form.changed.connect(self._update_journal_validation_state)
        self.journal_form.message.connect(lambda text: self._show_message(text, error=True))
        form_layout.addRow("仕訳明細", self.journal_form)
        # 旧属性名の互換
        self.debit_table = self.journal_form.debit_table
        self.credit_table = self.journal_form.credit_table
        self.journal_balance_label = self.journal_form.balance_label

        self.confirm_btn = QPushButton("確定")
        self.confirm_btn.setEnabled(False)
        self.confirm_btn.clicked.connect(self._on_confirm)
        form_layout.addRow("", self.confirm_btn)

        self.msg_label = QLabel()
        self.msg_label.setWordWrap(True)
        form_layout.addRow("", self.msg_label)

        root.addWidget(form_group)

    def _toggle_view(self) -> None:
        self.set_tile_mode(not self._tile_mode)
        self.view_mode_changed.emit(self._tile_mode)

    def set_tile_mode(self, tile_mode: bool) -> None:
        """タイル表示モードを直接指定する（シグナル発火なし）。タブ間同期に使用。"""
        if self._tile_mode == tile_mode:
            return
        self._tile_mode = tile_mode
        if tile_mode:
            self._stacked.setCurrentIndex(1)
            self.view_toggle_btn.setText("テキスト表示")
            self._populate_tiles()
        else:
            self._stacked.setCurrentIndex(0)
            self.view_toggle_btn.setText("サムネイル表示")

    # ------------------------------------------------------------------
    # 候補（自動補完）
    # ------------------------------------------------------------------

    def refresh_candidates(self) -> None:
        """店名・支払方法の候補を自動補完の保存内容から読み直す。"""
        stores: list[str] = []
        payments: list[str] = []
        if self._candidates is not None:
            try:
                stores = self._candidates.store_names()
                payments = self._candidates.payment_methods()
            except (OSError, ValueError):
                # 候補ファイルが読めなくても確定値の入力は続けられるようにする
                stores, payments = [], []
        _reset_combo(self.store_suggest, stores)
        _reset_combo(self.payment_suggest, payments)

    # ------------------------------------------------------------------
    # データ取得
    # ------------------------------------------------------------------

    def load_data(self, filters: dict | None = None, *, force_refresh: bool = False) -> None:
        """条件に一致する全件をバックグラウンドで取得して表示する。"""
        if filters is not None:
            self._filters = filters
        if self._service is None:
            return
        self._load_seq += 1
        seq = self._load_seq
        filters_snapshot = dict(self._filters)
        self._runner.submit(
            lambda: self._service.fetch_all(filters_snapshot, force_refresh=force_refresh),
            on_success=lambda items: self._on_loaded(seq, items),
            on_error=lambda exc: self._on_load_failed(seq, exc),
            label="確定値編集の一覧取得",
        )

    def refresh(self) -> None:
        """一覧を ETag 付きで再検証する（外部からも呼び出し可能）。"""
        self.load_data(force_refresh=True)

    def _on_loaded(self, seq: int, items: list[ImageMeta]) -> None:
        if seq != self._load_seq:
            return
        self._all_items = items
        self._populate()
        self._sync_current_item()

    def _on_load_failed(self, seq: int, exc: BaseException) -> None:
        if seq != self._load_seq:
            return
        self._show_message(f"データ取得エラー: {describe_api_error(exc)}", error=True)

    def _sync_current_item(self) -> None:
        """再取得後、選択中のレシートを最新データに差し替える。"""
        if self._current_item is None:
            return
        image_id = self._current_item.get("image_id")
        latest = next((i for i in self._all_items if i.get("image_id") == image_id), None)
        self._current_item = latest
        if latest is not None:
            # 入力中の値は保持し、選択行とステータスだけを最新に合わせる
            for row in range(self.table.rowCount()):
                cell = self.table.item(row, 0)
                if cell is not None and cell.text() == image_id:
                    self.table.blockSignals(True)
                    self.table.selectRow(row)
                    self.table.blockSignals(False)
                    break
        self._update_confirm_btn(str(latest.get("status") or "") if latest else None)

    # ------------------------------------------------------------------
    # 表示更新
    # ------------------------------------------------------------------

    def _populate(self) -> None:
        self._child_to_parent, self._parent_to_children = build_dup_maps(self._all_items)
        self._populate_table()
        if self._tile_mode:
            self._populate_tiles()

    def _populate_table(self) -> None:
        self.table.blockSignals(True)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        for item in self._all_items:
            row_data = image_meta_to_row(item)
            row = self.table.rowCount()
            self.table.insertRow(row)
            for col, val in enumerate(row_data):
                cell = QTableWidgetItem(val)
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, col, cell)
            dup_cell = QTableWidgetItem(dup_role_label(item, self._child_to_parent, self._parent_to_children))
            dup_cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, _DUP_COL, dup_cell)
            detail_btn = QPushButton("詳細")
            detail_btn.clicked.connect(lambda checked, d=item: self.detail_requested.emit(d))
            self.table.setCellWidget(row, _ACTION_COL, detail_btn)
        apply_row_colors(self.table, _STATUS_COL)
        self.table.setSortingEnabled(True)
        self.table.blockSignals(False)

    def _populate_tiles(self) -> None:
        """タイルビューをデータで更新する。"""
        tile_data = [
            {
                "image_id": item.get("image_id", "—"),
                "created_at": item.get("created_at", "—"),
                "status": item.get("status", ""),
                "dup_role": dup_role_key(item, self._child_to_parent, self._parent_to_children),
            }
            for item in self._all_items
        ]
        settings = load_settings()
        tile_w = settings.get("thumbnail_tile_width", 160)
        tile_h = settings.get("thumbnail_tile_height", 200)
        self.tile_view.set_items(tile_data, self._service, tile_w, tile_h)

    # ------------------------------------------------------------------
    # 選択・フォーム連携
    # ------------------------------------------------------------------

    def _on_selection_changed(self) -> None:
        selected = self.table.selectedItems()
        if not selected:
            self._current_item = None
            self._update_confirm_btn(None)
            return
        row = self.table.currentRow()
        image_id_cell = self.table.item(row, 0)
        if image_id_cell is None:
            return
        self._select(image_id_cell.text())

    def _on_tile_clicked(self, data: dict) -> None:
        """タイルクリック時: 詳細表示 + フォーム更新。"""
        self._select(str(data.get("image_id", "")))
        self.detail_requested.emit(data)

    def _select(self, image_id: str) -> None:
        item = next((i for i in self._all_items if i.get("image_id") == image_id), None)
        self._current_item = item
        if item is None:
            self._update_confirm_btn(None)
            return
        self._populate_form(item)
        self._update_confirm_btn(str(item.get("status") or ""))

    def _populate_form(self, item: ImageMeta) -> None:
        """ImageMeta からフォームに値を設定する。"""
        final: dict = item.get("final_receipt") or {}
        ocr: dict = item.get("ocr_receipt_info") or {}

        purchase_date = final.get("purchased_at") or ocr.get("purchased_at") or ""
        if purchase_date:
            date = QDate.fromString(format_display_date(str(purchase_date)), "yyyy-MM-dd")
            if date.isValid():
                self.edit_purchase_date.setDate(date)

        total = final.get("total_amount") if final.get("total_amount") is not None else ocr.get("total_amount")
        store = final.get("store_name") or ocr.get("store_name") or ""
        payment = final.get("payment_method") or ocr.get("payment_method") or ""
        journal = (final or ocr).get("journal_entry") or {}

        self.edit_store.setText(str(store))
        self.edit_payment.setText(str(payment))
        self.edit_total.setText(str(total) if total is not None else "")
        self.journal_form.load(journal, int(total) if isinstance(total, int) else None, str(payment))

    def _update_confirm_btn(self, status: str | None) -> None:
        """ステータスに応じて確定ボタンのテキスト・スタイル・活性状態を更新する。"""
        mode = confirm_mode(status)
        if mode == MODE_REVISE:
            self.confirm_btn.setText("遡及修正")
            self.confirm_btn.setStyleSheet(
                "QPushButton { background-color: #D32F2F; color: #FFFFFF; border-radius: 4px; }"
                "QPushButton:hover { background-color: #B71C1C; }"
            )
        elif status in ("FINAL_UPDATED_CHILD", "DROPPED"):
            self.confirm_btn.setText("確定")
            self.confirm_btn.setStyleSheet(
                "QPushButton { background-color: #9E9E9E; color: #FFFFFF; border-radius: 4px; }"
            )
        else:
            self.confirm_btn.setText("確定")
            self.confirm_btn.setStyleSheet("")
        self._update_journal_validation_state()

    def _on_total_amount_edited(self, text: str) -> None:
        self.journal_form.set_target_total(parse_int(text.strip()), rebalance=True)

    def _on_total_amount_changed(self, text: str) -> None:
        self.journal_form.set_target_total(parse_int(text.strip()))

    def _on_payment_changed(self, text: str) -> None:
        self.journal_form.set_payment_method(text.strip())
        self._update_journal_validation_state()

    def _update_journal_validation_state(self, *_args) -> None:
        if not hasattr(self, "confirm_btn"):
            return
        allowed = (
            self._current_item is not None
            and confirm_mode(str(self._current_item.get("status") or "")) is not None
            and not self._submitting
        )
        error = None
        if allowed:
            total_amount, error = parse_total_amount(self.edit_total.text())
            if total_amount is not None:
                _entry, error = self.journal_form.entry(total_amount, self.edit_payment.text().strip())
        self.confirm_btn.setEnabled(allowed and error is None)
        self.journal_form.show_validation(error)

    # ------------------------------------------------------------------
    # 確定・遡及修正
    # ------------------------------------------------------------------

    def _on_confirm(self) -> None:
        """確定ボタン押下時の処理。"""
        if self._current_item is None or self._finalization is None or self._submitting:
            return
        image_id = str(self._current_item.get("image_id") or "")
        status = str(self._current_item.get("status") or "")
        if not image_id:
            return

        total_amount, error = parse_total_amount(self.edit_total.text())
        if total_amount is None:
            self._show_message(error or "合計金額を入力してください。", error=True)
            return
        payment = self.edit_payment.text().strip()
        journal_entry, journal_error = self.journal_form.entry(total_amount, payment)
        if journal_error is not None:
            self._show_message(journal_error, error=True)
            self._update_journal_validation_state()
            return

        body = build_final_body(
            purchased_at=self.edit_purchase_date.date().toString("yyyy-MM-dd"),
            total_amount=total_amount,
            store_name=self.edit_store.text(),
            payment_method=payment,
            journal_entry=journal_entry,
        )
        self._set_submitting(True)
        self._runner.submit(
            lambda: self._finalization.submit(image_id, status, body),
            on_success=lambda _result: self._on_submitted(),
            on_error=lambda exc: self._show_message(f"送信エラー\n{describe_api_error(exc)}", error=True),
            on_finished=lambda: self._set_submitting(False),
            label=f"確定値の送信（{image_id}）",
        )

    def _on_submitted(self) -> None:
        self._show_message("送信しました。", error=False)
        self.refresh_candidates()
        self.list_refresh_needed.emit()
        self.refresh()

    def _set_submitting(self, submitting: bool) -> None:
        self._submitting = submitting
        self._update_journal_validation_state()

    def _show_message(self, text: str, *, error: bool = False) -> None:
        self.msg_label.setText(text)
        color = "#D32F2F" if error else "#388E3C"
        self.msg_label.setStyleSheet(f"color: {color}; font-size: 9pt;")


def _reset_combo(combo: QComboBox, values: list[str]) -> None:
    combo.blockSignals(True)
    combo.clear()
    combo.addItem(_PLACEHOLDER)
    combo.addItems(values)
    combo.blockSignals(False)
