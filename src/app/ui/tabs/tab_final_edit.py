from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QPushButton, QLabel, QLineEdit, QDateEdit, QComboBox, QHeaderView,
    QFrame, QFormLayout, QGroupBox, QStackedWidget, QMessageBox,
)
from PySide6.QtCore import Qt, QDate, Signal
import requests
from app.config import theme
from app.config.status_colors import apply_row_colors
from app.config.settings_io import load_settings
from app.models.types import ImageMeta
from app.ui.ui_utils import image_meta_to_row, build_dup_maps, extract_api_error, format_amount, format_display_date
from app.ui.widgets.tile_view import TileView

_HEADERS = ["レシートID", "アップロード日", "購入日", "合計金額", "店名", "支払方法", "ステータス", "親子", "操作"]

# ステータス値が格納される列インデックス
_STATUS_COL = 6
_DUP_COL = 7
_ACTION_COL = 8
_FETCH_FILTER_KEYS = ("status", "quality_level", "keyword", "since", "until", "exclude_duplicates")
_JOURNAL_ACCOUNT_COL = 0
_JOURNAL_AMOUNT_COL = 1
_JOURNAL_MEMO_COL = 2
_JOURNAL_HEADERS = ["科目", "金額", "メモ"]

_STORE_CANDIDATES = ["コンビニA", "スーパーB", "レストランC", "カフェD", "百貨店E"]
_PAYMENT_CANDIDATES = ["現金", "クレジット", "電子マネー", "QRコード"]
_EXPENSE_ACCOUNTS = [
    {"account_id": "454", "account_name": "食費", "account_type": "費用"},
    {"account_id": "455", "account_name": "外食費", "account_type": "費用"},
    {"account_id": "456", "account_name": "その他生活費", "account_type": "費用"},
    {"account_id": "458", "account_name": "趣味費", "account_type": "費用"},
    {"account_id": "459", "account_name": "交通費", "account_type": "費用"},
    {"account_id": "460", "account_name": "医療費", "account_type": "費用"},
    {"account_id": "461", "account_name": "特別費", "account_type": "費用"},
    {"account_id": "462", "account_name": "書籍費", "account_type": "費用"},
    {"account_id": "463", "account_name": "養育費", "account_type": "費用"},
    {"account_id": "464", "account_name": "経費", "account_type": "費用"},
    {"account_id": "465", "account_name": "被服費", "account_type": "費用"},
    {"account_id": "466", "account_name": "日用品費", "account_type": "費用"},
    {"account_id": "467", "account_name": "旅費", "account_type": "費用"},
    {"account_id": "490", "account_name": "雑費", "account_type": "費用"},
]
_CREDIT_ACCOUNTS = [
    {"account_id": "101", "account_name": "現金", "account_type": "資産"},
    {"account_id": "102", "account_name": "三菱口座", "account_type": "資産"},
    {"account_id": "106", "account_name": "PASMOチャージ済み", "account_type": "資産"},
    {"account_id": "107", "account_name": "SUICAチャージ済み", "account_type": "資産"},
    {"account_id": "221", "account_name": "当月クレカ利用", "account_type": "負債"},
]


class TabFinalEdit(QWidget):
    detail_requested = Signal(dict)
    list_refresh_needed = Signal()
    view_mode_changed = Signal(bool)  # True = タイル表示, False = テキスト表示

    def __init__(self, service=None, api_client=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._api_client = api_client
        self._tile_mode = False
        self._all_items: list[ImageMeta] = []
        self._filters: dict = {}
        self._current_item: ImageMeta | None = None
        self._child_to_parent: dict[str, str] = {}
        self._parent_to_children: dict[str, list[str]] = {}
        self._confirm_allowed_by_status = False
        self._updating_journal = False
        self._build_ui()
        self.load_data()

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
        self.edit_total.textChanged.connect(self._update_journal_validation_state)
        form_layout.addRow("合計金額", self.edit_total)

        store_row = QHBoxLayout()
        self.edit_store = QLineEdit()
        self.edit_store.setPlaceholderText("店名")
        self.store_suggest = QComboBox()
        self.store_suggest.addItem("候補から選択")
        self.store_suggest.addItems(_STORE_CANDIDATES)
        self.store_suggest.currentTextChanged.connect(
            lambda t: self.edit_store.setText(t) if t != "候補から選択" else None
        )
        store_row.addWidget(self.edit_store)
        store_row.addWidget(self.store_suggest)
        form_layout.addRow("店名", store_row)

        payment_row = QHBoxLayout()
        self.edit_payment = QLineEdit()
        self.edit_payment.setPlaceholderText("支払方法")
        self.payment_suggest = QComboBox()
        self.payment_suggest.addItem("候補から選択")
        self.payment_suggest.addItems(_PAYMENT_CANDIDATES)
        self.payment_suggest.currentTextChanged.connect(
            lambda t: self.edit_payment.setText(t) if t != "候補から選択" else None
        )
        payment_row.addWidget(self.edit_payment)
        payment_row.addWidget(self.payment_suggest)
        form_layout.addRow("支払方法", payment_row)

        journal_widget = QWidget()
        journal_layout = QHBoxLayout(journal_widget)
        journal_layout.setContentsMargins(0, 0, 0, 0)
        journal_layout.setSpacing(theme.MARGIN)

        debit_group = QGroupBox("借方")
        debit_layout = QVBoxLayout(debit_group)
        self.debit_table = _create_journal_table()
        debit_layout.addWidget(self.debit_table)
        debit_buttons = QHBoxLayout()
        self.add_debit_btn = QPushButton("追加")
        self.add_debit_btn.clicked.connect(lambda: self._add_journal_line("debit"))
        self.remove_debit_btn = QPushButton("削除")
        self.remove_debit_btn.setProperty("flat", "true")
        self.remove_debit_btn.clicked.connect(lambda: self._remove_selected_journal_line("debit"))
        debit_buttons.addWidget(self.add_debit_btn)
        debit_buttons.addWidget(self.remove_debit_btn)
        debit_layout.addLayout(debit_buttons)

        credit_group = QGroupBox("貸方")
        credit_layout = QVBoxLayout(credit_group)
        self.credit_table = _create_journal_table()
        credit_layout.addWidget(self.credit_table)
        credit_buttons = QHBoxLayout()
        self.add_credit_btn = QPushButton("追加")
        self.add_credit_btn.clicked.connect(lambda: self._add_journal_line("credit"))
        self.remove_credit_btn = QPushButton("削除")
        self.remove_credit_btn.setProperty("flat", "true")
        self.remove_credit_btn.clicked.connect(lambda: self._remove_selected_journal_line("credit"))
        credit_buttons.addWidget(self.add_credit_btn)
        credit_buttons.addWidget(self.remove_credit_btn)
        credit_layout.addLayout(credit_buttons)

        journal_layout.addWidget(debit_group)
        journal_layout.addWidget(credit_group)
        form_layout.addRow("仕訳明細", journal_widget)

        self.journal_balance_label = QLabel()
        self.journal_balance_label.setWordWrap(True)
        form_layout.addRow("", self.journal_balance_label)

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
    # データ取得
    # ------------------------------------------------------------------

    def load_data(self, filters: dict | None = None, *, force_refresh: bool = False) -> None:
        """サービスまたはAPIクライアントからデータを取得してテーブルを更新する。"""
        if filters is not None:
            self._filters = filters
        if self._service is not None:
            fetch_params = {k: v for k, v in self._filters.items() if k in _FETCH_FILTER_KEYS}
            try:
                self._all_items = self._service.fetch_list(
                    force_refresh=force_refresh,
                    **fetch_params,
                )
            except Exception as exc:
                self._show_message(f"データ取得エラー: {exc}", error=True)
                return
        elif self._api_client is not None:
            try:
                self._all_items = self._api_client.list_receipts()
            except Exception as exc:
                self._show_message(f"データ取得エラー: {exc}", error=True)
                return
        self._populate()

    def refresh(self) -> None:
        """一覧を強制再取得する（外部からも呼び出し可能）。"""
        if self._service is not None:
            self._service.invalidate_cache()
        self.load_data(force_refresh=True)

    # ------------------------------------------------------------------
    # 表示更新
    # ------------------------------------------------------------------

    def _populate(self) -> None:
        self._child_to_parent, self._parent_to_children = build_dup_maps(self._all_items)
        self._populate_table()
        if self._tile_mode:
            self._populate_tiles()

    def _populate_table(self) -> None:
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
            dup_cell = QTableWidgetItem(_dup_role_label(item, self._child_to_parent, self._parent_to_children))
            dup_cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, _DUP_COL, dup_cell)
            detail_btn = QPushButton("詳細")
            detail_btn.clicked.connect(lambda checked, d=item: self.detail_requested.emit(d))
            self.table.setCellWidget(row, _ACTION_COL, detail_btn)
        apply_row_colors(self.table, _STATUS_COL)
        self.table.setSortingEnabled(True)

    def _populate_tiles(self) -> None:
        """タイルビューをデータで更新する。"""
        tile_data = [
            {
                "image_id": item.get("image_id", "—"),
                "created_at": item.get("created_at", "—"),
                "status": item.get("status", ""),
                "dup_role": _dup_role_key(item, self._child_to_parent, self._parent_to_children),
            }
            for item in self._all_items
        ]
        settings = load_settings()
        tile_w = settings.get("thumbnail_tile_width", 160)
        tile_h = settings.get("thumbnail_tile_height", 200)
        self.tile_view.set_items(tile_data, self._api_client, tile_w, tile_h)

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
        image_id = image_id_cell.text()
        item = next((i for i in self._all_items if i.get("image_id") == image_id), None)
        self._current_item = item
        if item is None:
            return
        self._populate_form(item)
        self._update_confirm_btn(str(item.get("status") or ""))

    def _on_tile_clicked(self, data: dict) -> None:
        """タイルクリック時: 詳細表示 + フォーム更新。"""
        image_id = data.get("image_id", "")
        item = next((i for i in self._all_items if i.get("image_id") == image_id), None)
        self._current_item = item
        if item is not None:
            self._populate_form(item)
            self._update_confirm_btn(str(item.get("status") or ""))
        self.detail_requested.emit(data)

    def _populate_form(self, item: ImageMeta) -> None:
        """ImageMeta からフォームに値を設定する。"""
        final: dict = item.get("final_receipt") or {}
        ocr: dict = item.get("ocr_receipt_info") or {}

        purchase_date = (
            final.get("purchased_at")
            or ocr.get("purchased_at")
            or item.get("purchase_date")
            or ""
        )
        if purchase_date:
            date = QDate.fromString(format_display_date(str(purchase_date)), "yyyy-MM-dd")
            if date.isValid():
                self.edit_purchase_date.setDate(date)

        total = final.get("total_amount") if final.get("total_amount") is not None else ocr.get("total_amount")
        self.edit_total.setText(str(total) if total is not None else "")

        store = final.get("store_name") or ocr.get("store_name") or item.get("store_name") or ""
        self.edit_store.setText(str(store))

        payment = (
            final.get("payment_method")
            or ocr.get("payment_method")
            or item.get("payment_method")
            or ""
        )
        self.edit_payment.setText(str(payment))

        journal = (final or ocr).get("journal_entry") or {}
        self._load_journal_lines(
            journal,
            int(total) if isinstance(total, int) else None,
            str(payment),
        )

    def _update_confirm_btn(self, status: str | None) -> None:
        """ステータスに応じて確定ボタンのテキスト・スタイル・活性状態を更新する。"""
        if status is None:
            self.confirm_btn.setText("確定")
            self._confirm_allowed_by_status = False
            self.confirm_btn.setStyleSheet("")
        elif status == "FINAL_UPDATED":
            self.confirm_btn.setText("遡及修正")
            self._confirm_allowed_by_status = True
            self.confirm_btn.setStyleSheet(
                "QPushButton { background-color: #D32F2F; color: #FFFFFF; border-radius: 4px; }"
                "QPushButton:hover { background-color: #B71C1C; }"
            )
        elif status in ("FINAL_UPDATED_CHILD", "DROPPED"):
            self.confirm_btn.setText("確定")
            self._confirm_allowed_by_status = False
            self.confirm_btn.setStyleSheet(
                "QPushButton { background-color: #9E9E9E; color: #FFFFFF; border-radius: 4px; }"
            )
        else:
            self.confirm_btn.setText("確定")
            self._confirm_allowed_by_status = True
            self.confirm_btn.setStyleSheet("")
        self._update_journal_validation_state()

    # ------------------------------------------------------------------
    # 確定・遡及修正
    # ------------------------------------------------------------------

    def _on_confirm(self) -> None:
        """確定ボタン押下時の処理。"""
        if self._current_item is None or self._api_client is None:
            return
        image_id = str(self._current_item.get("image_id") or "")
        status = str(self._current_item.get("status") or "")
        if not image_id:
            return

        purchase_date = self.edit_purchase_date.date().toString("yyyy-MM-dd")
        total_text = self.edit_total.text().strip()
        store = self.edit_store.text().strip()
        payment = self.edit_payment.text().strip()

        if not total_text:
            self._show_message("合計金額を入力してください。", error=True)
            return
        try:
            total_amount = int(total_text)
        except ValueError:
            self._show_message("合計金額は整数値を入力してください。", error=True)
            return

        journal_entry, journal_error = self._current_journal_entry(total_amount, payment)
        if journal_error is not None:
            self._show_message(journal_error, error=True)
            self._update_journal_validation_state()
            return

        body = {
            "purchased_at": purchase_date,
            "total_amount": total_amount,
            "store_name": store,
            "payment_method": payment,
            "journal_entry": journal_entry,
        }

        try:
            if status == "FINAL_UPDATED":
                self._api_client.revise_final_receipt(image_id, body)
            else:
                self._api_client.finalize_receipt(image_id, body)
        except requests.HTTPError as exc:
            self._show_api_error(exc)
            return
        except Exception as exc:
            self._show_message(f"送信エラー: {exc}", error=True)
            return

        self._show_message("送信しました。", error=False)
        self.list_refresh_needed.emit()
        self.refresh()

    # ------------------------------------------------------------------
    # 仕訳明細編集
    # ------------------------------------------------------------------

    def _load_journal_lines(self, journal: dict, total_amount: int | None, payment_method: str) -> None:
        self._updating_journal = True
        try:
            self.debit_table.setRowCount(0)
            self.credit_table.setRowCount(0)

            debit_lines = journal.get("debit_lines") or []
            credit_lines = journal.get("credit_lines") or []
            if not debit_lines:
                debit_lines = [
                    {
                        "account_id": "490",
                        "account_name": "雑費",
                        "account_type": "費用",
                        "amount": total_amount or 0,
                        "memo": None,
                    }
                ]
            if not credit_lines:
                credit_lines = [
                    {
                        "account_id": _infer_credit_account_id(payment_method),
                        "amount": total_amount or 0,
                        "memo": f"支払手段: {payment_method}" if payment_method else None,
                    }
                ]
            for line in debit_lines:
                self._add_journal_line("debit", line, update=False)
            for line in credit_lines:
                self._add_journal_line("credit", line, update=False)
        finally:
            self._updating_journal = False
        self._update_journal_validation_state()

    def _add_journal_line(self, side: str, line: dict | None = None, *, update: bool = True) -> None:
        table = self._journal_table(side)
        accounts = _accounts_for_side(side)
        default_account_id = _default_account_id_for_side(side, self.edit_payment.text().strip())
        row = table.rowCount()
        table.insertRow(row)

        account_combo = QComboBox()
        for account in accounts:
            account_combo.addItem(_account_label(account), account)
        line_account = _account_from_line(line or {}, side)
        if line_account is not None and not _combo_has_account(account_combo, str(line_account.get("account_id") or "")):
            account_combo.addItem(_account_label(line_account), line_account)
        _select_account(account_combo, str((line or {}).get("account_id") or default_account_id))
        account_combo.currentIndexChanged.connect(self._update_journal_validation_state)
        table.setCellWidget(row, _JOURNAL_ACCOUNT_COL, account_combo)

        amount_edit = QLineEdit()
        amount_edit.setPlaceholderText("0")
        amount = (line or {}).get("amount")
        if amount is None and update:
            amount = self._suggest_new_line_amount(side)
        amount_edit.setText(str(amount if amount is not None else 0))
        amount_edit.textEdited.connect(lambda _text, editor=amount_edit, s=side: self._on_journal_amount_edited(s, editor))
        amount_edit.textChanged.connect(self._update_journal_validation_state)
        table.setCellWidget(row, _JOURNAL_AMOUNT_COL, amount_edit)

        memo_edit = QLineEdit()
        memo_edit.setText(str((line or {}).get("memo") or ""))
        memo_edit.textChanged.connect(self._update_journal_validation_state)
        table.setCellWidget(row, _JOURNAL_MEMO_COL, memo_edit)

        if update:
            self._update_journal_validation_state()

    def _remove_selected_journal_line(self, side: str) -> None:
        table = self._journal_table(side)
        if table.rowCount() <= 1:
            self._show_message("仕訳明細は借方・貸方それぞれ1行以上必要です。", error=True)
            return
        row = table.currentRow()
        if row < 0:
            row = table.rowCount() - 1
        table.removeRow(row)
        self._update_journal_validation_state()

    def _on_total_amount_edited(self) -> None:
        total_amount = _parse_int(self.edit_total.text().strip())
        if total_amount is None:
            self._update_journal_validation_state()
            return
        self._updating_journal = True
        try:
            for side in ("debit", "credit"):
                table = self._journal_table(side)
                if table.rowCount() == 1:
                    _set_row_amount(table, 0, total_amount)
                elif table.rowCount() == 2:
                    self._rebalance_two_line_side(side, edited_row=0, target_total=total_amount)
        finally:
            self._updating_journal = False
        self._update_journal_validation_state()

    def _on_journal_amount_edited(self, side: str, editor: QLineEdit) -> None:
        if self._updating_journal:
            return
        table = self._journal_table(side)
        edited_row = _row_for_widget(table, editor)
        if edited_row is None:
            self._update_journal_validation_state()
            return
        target_total = _parse_int(self.edit_total.text().strip())
        if target_total is None:
            target_total = _journal_table_total(self._journal_table(_opposite_side(side)))
        self._updating_journal = True
        try:
            self._rebalance_two_line_side(side, edited_row=edited_row, target_total=target_total)
        finally:
            self._updating_journal = False
        self._update_journal_validation_state()

    def _rebalance_two_line_side(self, side: str, *, edited_row: int, target_total: int) -> None:
        table = self._journal_table(side)
        if table.rowCount() != 2:
            return
        adjustable_row = 1 - edited_row
        fixed_total = sum(
            _row_amount(table, row) or 0
            for row in range(table.rowCount())
            if row != adjustable_row
        )
        _set_row_amount(table, adjustable_row, max(target_total - fixed_total, 0))

    def _suggest_new_line_amount(self, side: str) -> int:
        target_total = _parse_int(self.edit_total.text().strip())
        if target_total is None:
            target_total = _journal_table_total(self._journal_table(_opposite_side(side)))
        return max(target_total - _journal_table_total(self._journal_table(side)), 0)

    def _current_journal_entry(self, total_amount: int, payment_method: str) -> tuple[dict | None, str | None]:
        debit_lines, debit_error = self._journal_lines("debit")
        if debit_error is not None:
            return None, debit_error
        credit_lines, credit_error = self._journal_lines("credit")
        if credit_error is not None:
            return None, credit_error

        debit_total = _journal_lines_total(debit_lines)
        credit_total = _journal_lines_total(credit_lines)
        if debit_total != credit_total:
            return None, "借方合計と貸方合計が一致していないため送信できません。"
        if debit_total != total_amount:
            return None, "仕訳合計が合計金額と一致していないため送信できません。"
        return build_journal_entry(total_amount, payment_method, debit_lines, credit_lines), None

    def _journal_lines(self, side: str) -> tuple[list[dict], str | None]:
        table = self._journal_table(side)
        side_label = "借方" if side == "debit" else "貸方"
        if table.rowCount() == 0:
            return [], f"{side_label}明細を1行以上入力してください。"
        lines: list[dict] = []
        for row in range(table.rowCount()):
            account = _row_account(table, row)
            amount = _row_amount(table, row)
            if account is None:
                return [], f"{side_label}{row + 1}行目の科目を選択してください。"
            if amount is None:
                return [], f"{side_label}{row + 1}行目の金額は整数値を入力してください。"
            if amount < 0:
                return [], f"{side_label}{row + 1}行目の金額は0以上にしてください。"
            memo_widget = table.cellWidget(row, _JOURNAL_MEMO_COL)
            memo = memo_widget.text().strip() if isinstance(memo_widget, QLineEdit) else ""
            lines.append(
                {
                    "side": side,
                    "account_id": account.get("account_id"),
                    "account_name": account.get("account_name"),
                    "account_type": account.get("account_type"),
                    "amount": amount,
                    "item_name": None,
                    "memo": memo or None,
                    "tax_included": True,
                }
            )
        return lines, None

    def _update_journal_validation_state(self, *_args) -> None:
        if not hasattr(self, "confirm_btn") or self._updating_journal:
            return
        total_amount = _parse_int(self.edit_total.text().strip())
        debit_total = _journal_table_total(self.debit_table) if hasattr(self, "debit_table") else 0
        credit_total = _journal_table_total(self.credit_table) if hasattr(self, "credit_table") else 0
        summary = f"借方合計 {format_amount(debit_total)} / 貸方合計 {format_amount(credit_total)}"

        error = None
        if self._current_item is not None and self._confirm_allowed_by_status:
            if total_amount is None:
                error = "合計金額は整数値を入力してください。"
            else:
                _journal_entry, error = self._current_journal_entry(total_amount, self.edit_payment.text().strip())
        self.confirm_btn.setEnabled(self._confirm_allowed_by_status and error is None)
        if error:
            self.journal_balance_label.setText(f"{summary}\n{error}")
            self.journal_balance_label.setStyleSheet("color: #D32F2F; font-size: 9pt;")
        else:
            self.journal_balance_label.setText(summary)
            self.journal_balance_label.setStyleSheet("color: #388E3C; font-size: 9pt;")

    def _journal_table(self, side: str) -> QTableWidget:
        return self.debit_table if side == "debit" else self.credit_table

    def _show_message(self, text: str, *, error: bool = False) -> None:
        self.msg_label.setText(text)
        color = "#D32F2F" if error else "#388E3C"
        self.msg_label.setStyleSheet(f"color: {color}; font-size: 9pt;")

    def _show_api_error(self, exc: requests.HTTPError) -> None:
        """HTTPErrorからAPIエラー詳細を抽出してメッセージラベルに表示する。"""
        detail = extract_api_error(exc)
        self._show_message(f"送信エラー\n{detail}", error=True)


# ---------------------------------------------------------------------------
# 親子ロール表示ヘルパー
# ---------------------------------------------------------------------------

def _dup_role_key(
    item: ImageMeta,
    child_to_parent: dict[str, str],
    parent_to_children: dict[str, list[str]],
) -> str | None:
    """タイルに付与する dup_role キー（"parent" / "child" / None）を返す。"""
    iid = str(item.get("image_id") or "")
    if iid in parent_to_children:
        return "parent"
    if iid in child_to_parent:
        return "child"
    return None


def _dup_role_label(
    item: ImageMeta,
    child_to_parent: dict[str, str],
    parent_to_children: dict[str, list[str]],
) -> str:
    """テーブルの「親子」セルに表示するラベル文字列を返す。"""
    iid = str(item.get("image_id") or "")
    if iid in parent_to_children:
        n = len(parent_to_children[iid])
        return f"👑 親（子{n}枚）"
    if iid in child_to_parent:
        return f"🔗 子"
    return "—"


def build_journal_entry(
    total_amount: int,
    payment_method: str,
    debit_lines: list[dict] | dict,
    credit_lines: list[dict] | dict,
) -> dict:
    """確定送信用の JournalEntry を生成する。"""
    if isinstance(debit_lines, dict):
        debit_lines = [_account_line("debit", debit_lines, total_amount, None)]
    if isinstance(credit_lines, dict):
        credit_lines = [
            _account_line(
                "credit",
                credit_lines,
                total_amount,
                f"支払手段: {payment_method}" if payment_method else None,
            )
        ]
    return {
        "debit_lines": debit_lines,
        "credit_lines": credit_lines,
        "total_amount": total_amount,
        "payment_method_detail": payment_method or None,
        "is_tax_included": True,
    }


def _account_line(side: str, account: dict, amount: int, memo: str | None) -> dict:
    return {
        "side": side,
        "account_id": account["account_id"],
        "account_name": account["account_name"],
        "account_type": account["account_type"],
        "amount": amount,
        "item_name": None,
        "memo": memo,
        "tax_included": True,
    }


def _create_journal_table() -> QTableWidget:
    table = QTableWidget(0, len(_JOURNAL_HEADERS))
    table.setHorizontalHeaderLabels(_JOURNAL_HEADERS)
    table.horizontalHeader().setSectionResizeMode(_JOURNAL_ACCOUNT_COL, QHeaderView.ResizeMode.Stretch)
    table.horizontalHeader().setSectionResizeMode(_JOURNAL_AMOUNT_COL, QHeaderView.ResizeMode.Fixed)
    table.horizontalHeader().setSectionResizeMode(_JOURNAL_MEMO_COL, QHeaderView.ResizeMode.Stretch)
    table.setColumnWidth(_JOURNAL_AMOUNT_COL, 90)
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setMinimumHeight(120)
    return table


def _account_label(account: dict) -> str:
    return f'{account["account_id"]} {account["account_name"]}'


def _select_account(combo: QComboBox, account_id: str) -> None:
    for index in range(combo.count()):
        account = combo.itemData(index)
        if isinstance(account, dict) and account.get("account_id") == account_id:
            combo.setCurrentIndex(index)
            return


def _combo_has_account(combo: QComboBox, account_id: str) -> bool:
    return any(
        isinstance(combo.itemData(index), dict)
        and combo.itemData(index).get("account_id") == account_id
        for index in range(combo.count())
    )


def _account_from_line(line: dict, side: str) -> dict | None:
    account_id = line.get("account_id")
    account_name = line.get("account_name")
    account_type = line.get("account_type")
    if account_id is None or account_name is None or account_type is None:
        return None
    return {
        "account_id": str(account_id),
        "account_name": str(account_name),
        "account_type": str(account_type),
    }


def _accounts_for_side(side: str) -> list[dict]:
    return _EXPENSE_ACCOUNTS if side == "debit" else _CREDIT_ACCOUNTS


def _default_account_id_for_side(side: str, payment_method: str) -> str:
    return "490" if side == "debit" else _infer_credit_account_id(payment_method)


def _opposite_side(side: str) -> str:
    return "credit" if side == "debit" else "debit"


def _row_for_widget(table: QTableWidget, widget: QLineEdit) -> int | None:
    for row in range(table.rowCount()):
        if table.cellWidget(row, _JOURNAL_AMOUNT_COL) is widget:
            return row
    return None


def _row_account(table: QTableWidget, row: int) -> dict | None:
    widget = table.cellWidget(row, _JOURNAL_ACCOUNT_COL)
    if not isinstance(widget, QComboBox):
        return None
    account = widget.currentData()
    return account if isinstance(account, dict) else None


def _row_amount(table: QTableWidget, row: int) -> int | None:
    widget = table.cellWidget(row, _JOURNAL_AMOUNT_COL)
    if not isinstance(widget, QLineEdit):
        return None
    return _parse_int(widget.text().strip())


def _set_row_amount(table: QTableWidget, row: int, amount: int) -> None:
    widget = table.cellWidget(row, _JOURNAL_AMOUNT_COL)
    if isinstance(widget, QLineEdit):
        widget.setText(str(amount))


def _parse_int(text: str) -> int | None:
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _journal_table_total(table: QTableWidget) -> int:
    total = 0
    for row in range(table.rowCount()):
        amount = _row_amount(table, row)
        if amount is not None:
            total += amount
    return total


def _journal_lines_total(lines: list[dict]) -> int:
    return sum(int(line.get("amount") or 0) for line in lines)


def _infer_credit_account_id(payment_method: str) -> str:
    upper = payment_method.upper()
    if "現金" in payment_method or "CASH" in upper:
        return "101"
    if "PASMO" in upper:
        return "106"
    if "SUICA" in upper or "スイカ" in payment_method:
        return "107"
    if any(token in payment_method for token in ("口座", "振込", "引落", "デビット")):
        return "102"
    return "221"
