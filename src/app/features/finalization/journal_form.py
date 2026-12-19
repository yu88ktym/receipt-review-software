"""確定値編集タブの仕訳明細フォーム（借方・貸方の明細テーブル）。"""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QTableWidget, QVBoxLayout, QWidget,
)

from app.features.finalization import journal as jr
from app.shared.config import theme
from app.shared.ui.formatters import format_amount

_ACCOUNT_COL = 0
_AMOUNT_COL = 1
_MEMO_COL = 2
_HEADERS = ["科目", "金額", "メモ"]


class JournalForm(QWidget):
    """借方・貸方の明細を編集するフォーム。

    明細が1〜2行の側は、合計金額や他方の行の金額変更に合わせて自動で金額を調整する。
    """

    changed = Signal()
    message = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._updating = False
        self._target_total: int | None = None
        self._payment_method = ""
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(theme.MARGIN)

        sides = QHBoxLayout()
        sides.setSpacing(theme.MARGIN)
        self.debit_table, self.add_debit_btn, self.remove_debit_btn = self._build_side(sides, jr.DEBIT)
        self.credit_table, self.add_credit_btn, self.remove_credit_btn = self._build_side(sides, jr.CREDIT)
        root.addLayout(sides)

        self.balance_label = QLabel()
        self.balance_label.setWordWrap(True)
        root.addWidget(self.balance_label)

    def _build_side(self, parent: QHBoxLayout, side: str) -> tuple[QTableWidget, QPushButton, QPushButton]:
        group = QGroupBox(jr.side_label(side))
        layout = QVBoxLayout(group)
        table = _create_table()
        layout.addWidget(table)
        buttons = QHBoxLayout()
        add_btn = QPushButton("追加")
        add_btn.clicked.connect(lambda: self.add_line(side))
        remove_btn = QPushButton("削除")
        remove_btn.setProperty("flat", "true")
        remove_btn.clicked.connect(lambda: self.remove_selected_line(side))
        buttons.addWidget(add_btn)
        buttons.addWidget(remove_btn)
        layout.addLayout(buttons)
        parent.addWidget(group)
        return table, add_btn, remove_btn

    # ------------------------------------------------------------------
    # 公開インターフェース
    # ------------------------------------------------------------------

    def load(self, journal: dict, total_amount: int | None, payment_method: str) -> None:
        """既存の仕訳（無ければ初期明細）をフォームへ読み込む。"""
        self._payment_method = payment_method
        self._target_total = total_amount
        default_debit, default_credit = jr.default_lines(total_amount, payment_method)
        self._updating = True
        try:
            self.debit_table.setRowCount(0)
            self.credit_table.setRowCount(0)
            for line in journal.get("debit_lines") or default_debit:
                self.add_line(jr.DEBIT, line, update=False)
            for line in journal.get("credit_lines") or default_credit:
                self.add_line(jr.CREDIT, line, update=False)
        finally:
            self._updating = False
        self._emit_changed()

    def set_payment_method(self, payment_method: str) -> None:
        self._payment_method = payment_method

    def set_target_total(self, total_amount: int | None, *, rebalance: bool = False) -> None:
        """合計金額を設定する。rebalance=True なら1〜2行の側の金額を合わせる。"""
        self._target_total = total_amount
        if rebalance and total_amount is not None:
            self._updating = True
            try:
                for side in (jr.DEBIT, jr.CREDIT):
                    table = self.table(side)
                    if table.rowCount() == 1:
                        _set_row_amount(table, 0, total_amount)
                    elif table.rowCount() == 2:
                        self._rebalance_two_lines(side, edited_row=0, target_total=total_amount)
            finally:
                self._updating = False
        self._emit_changed()

    def entry(self, total_amount: int, payment_method: str) -> tuple[dict | None, str | None]:
        """送信用の JournalEntry と、送信できない場合の理由を返す。"""
        debit_lines, error = self.lines(jr.DEBIT)
        if error is not None:
            return None, error
        credit_lines, error = self.lines(jr.CREDIT)
        if error is not None:
            return None, error
        error = jr.validate_journal(debit_lines, credit_lines, total_amount)
        if error is not None:
            return None, error
        return jr.build_journal_entry(total_amount, payment_method, debit_lines, credit_lines), None

    def lines(self, side: str) -> tuple[list[dict], str | None]:
        table = self.table(side)
        label = jr.side_label(side)
        if table.rowCount() == 0:
            return [], f"{label}明細を1行以上入力してください。"
        lines: list[dict] = []
        for row in range(table.rowCount()):
            account = _row_account(table, row)
            amount = _row_amount(table, row)
            if account is None:
                return [], f"{label}{row + 1}行目の科目を選択してください。"
            if amount is None:
                return [], f"{label}{row + 1}行目の金額は整数値を入力してください。"
            if amount < 0:
                return [], f"{label}{row + 1}行目の金額は0以上にしてください。"
            memo_widget = table.cellWidget(row, _MEMO_COL)
            memo = memo_widget.text().strip() if isinstance(memo_widget, QLineEdit) else ""
            lines.append({
                "side": side,
                "account_id": account.get("account_id"),
                "account_name": account.get("account_name"),
                "account_type": account.get("account_type"),
                "amount": amount,
                "item_name": None,
                "memo": memo or None,
                "tax_included": True,
            })
        return lines, None

    def totals(self) -> tuple[int, int]:
        return _table_total(self.debit_table), _table_total(self.credit_table)

    def show_validation(self, error: str | None) -> None:
        debit_total, credit_total = self.totals()
        summary = f"借方合計 {format_amount(debit_total)} / 貸方合計 {format_amount(credit_total)}"
        if error:
            self.balance_label.setText(f"{summary}\n{error}")
            self.balance_label.setStyleSheet("color: #D32F2F; font-size: 9pt;")
        else:
            self.balance_label.setText(summary)
            self.balance_label.setStyleSheet("color: #388E3C; font-size: 9pt;")

    def table(self, side: str) -> QTableWidget:
        return self.debit_table if side == jr.DEBIT else self.credit_table

    # ------------------------------------------------------------------
    # 明細の追加・削除・金額調整
    # ------------------------------------------------------------------

    def add_line(self, side: str, line: dict | None = None, *, update: bool = True) -> None:
        table = self.table(side)
        line = line or {}
        row = table.rowCount()
        table.insertRow(row)

        combo = QComboBox()
        for account in jr.accounts_for_side(side):
            combo.addItem(jr.account_label(account), account)
        line_account = jr.account_from_line(line)
        if line_account is not None and not _combo_has_account(combo, line_account["account_id"]):
            combo.addItem(jr.account_label(line_account), line_account)
        default_id = jr.default_account_id_for_side(side, self._payment_method)
        _select_account(combo, str(line.get("account_id") or default_id))
        combo.currentIndexChanged.connect(self._emit_changed)
        table.setCellWidget(row, _ACCOUNT_COL, combo)

        amount_edit = QLineEdit()
        amount_edit.setPlaceholderText("0")
        amount = line.get("amount")
        if amount is None and update:
            amount = self._suggest_new_line_amount(side)
        amount_edit.setText(str(amount if amount is not None else 0))
        amount_edit.textEdited.connect(lambda _text, editor=amount_edit, s=side: self._on_amount_edited(s, editor))
        amount_edit.textChanged.connect(self._emit_changed)
        table.setCellWidget(row, _AMOUNT_COL, amount_edit)

        memo_edit = QLineEdit()
        memo_edit.setText(str(line.get("memo") or ""))
        memo_edit.textChanged.connect(self._emit_changed)
        table.setCellWidget(row, _MEMO_COL, memo_edit)

        if update:
            self._emit_changed()

    def remove_selected_line(self, side: str) -> None:
        table = self.table(side)
        if table.rowCount() <= 1:
            self.message.emit("仕訳明細は借方・貸方それぞれ1行以上必要です。")
            return
        row = table.currentRow()
        if row < 0:
            row = table.rowCount() - 1
        table.removeRow(row)
        self._emit_changed()

    def _on_amount_edited(self, side: str, editor: QLineEdit) -> None:
        if self._updating:
            return
        table = self.table(side)
        edited_row = _row_for_widget(table, editor)
        if edited_row is not None:
            self._updating = True
            try:
                self._rebalance_two_lines(side, edited_row=edited_row, target_total=self._target_for(side))
            finally:
                self._updating = False
        self._emit_changed()

    def _rebalance_two_lines(self, side: str, *, edited_row: int, target_total: int) -> None:
        table = self.table(side)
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
        return max(self._target_for(side) - _table_total(self.table(side)), 0)

    def _target_for(self, side: str) -> int:
        if self._target_total is not None:
            return self._target_total
        return _table_total(self.table(jr.opposite_side(side)))

    def _emit_changed(self, *_args) -> None:
        if not self._updating:
            self.changed.emit()


def _create_table() -> QTableWidget:
    table = QTableWidget(0, len(_HEADERS))
    table.setHorizontalHeaderLabels(_HEADERS)
    table.horizontalHeader().setSectionResizeMode(_ACCOUNT_COL, QHeaderView.ResizeMode.Stretch)
    table.horizontalHeader().setSectionResizeMode(_AMOUNT_COL, QHeaderView.ResizeMode.Fixed)
    table.horizontalHeader().setSectionResizeMode(_MEMO_COL, QHeaderView.ResizeMode.Stretch)
    table.setColumnWidth(_AMOUNT_COL, 90)
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setMinimumHeight(120)
    return table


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


def _row_for_widget(table: QTableWidget, widget: QLineEdit) -> int | None:
    for row in range(table.rowCount()):
        if table.cellWidget(row, _AMOUNT_COL) is widget:
            return row
    return None


def _row_account(table: QTableWidget, row: int) -> dict | None:
    widget = table.cellWidget(row, _ACCOUNT_COL)
    if not isinstance(widget, QComboBox):
        return None
    account = widget.currentData()
    return account if isinstance(account, dict) else None


def _row_amount(table: QTableWidget, row: int) -> int | None:
    widget = table.cellWidget(row, _AMOUNT_COL)
    if not isinstance(widget, QLineEdit):
        return None
    return jr.parse_int(widget.text().strip())


def _set_row_amount(table: QTableWidget, row: int, amount: int) -> None:
    widget = table.cellWidget(row, _AMOUNT_COL)
    if isinstance(widget, QLineEdit):
        widget.setText(str(amount))


def _table_total(table: QTableWidget) -> int:
    return sum(_row_amount(table, row) or 0 for row in range(table.rowCount()))
