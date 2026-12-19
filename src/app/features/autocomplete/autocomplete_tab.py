"""自動補完設定タブ。店名・支払方法の「表記ゆれ → 正規化後」を編集して保存する。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.features.autocomplete.store import (
    PAYMENT_METHOD,
    STORE_NAME,
    AutocompleteStore,
)
from app.shared.config import theme

_HEADERS = ["表記ゆれ", "正規化後", "削除"]
_DELETE_COL = len(_HEADERS) - 1
_TITLES = {STORE_NAME: "店名", PAYMENT_METHOD: "支払方法"}


class _MappingSection(QGroupBox):
    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        layout = QVBoxLayout(self)
        layout.setSpacing(theme.MARGIN)

        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_DELETE_COL, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(_DELETE_COL, 70)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table)

        add_row = QHBoxLayout()
        self.variant_edit = QLineEdit()
        self.variant_edit.setPlaceholderText("表記ゆれ")
        self.normalized_edit = QLineEdit()
        self.normalized_edit.setPlaceholderText("正規化後")
        self.add_btn = QPushButton("登録")
        add_row.addWidget(self.variant_edit)
        add_row.addWidget(self.normalized_edit)
        add_row.addWidget(self.add_btn)
        layout.addLayout(add_row)


class TabAutocomplete(QWidget):
    """候補の編集画面。保存すると ``changed`` を発火し、確定値編集の候補へ反映させる。"""

    changed = Signal()

    def __init__(self, store: AutocompleteStore | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._store = store if store is not None else AutocompleteStore()
        self._sections: dict[str, _MappingSection] = {}
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        root.setSpacing(theme.MARGIN)

        for index, field in enumerate((STORE_NAME, PAYMENT_METHOD)):
            if index:
                root.addWidget(_divider())
            section = _MappingSection(_TITLES[field])
            section.add_btn.clicked.connect(lambda checked=False, f=field: self._on_add(f))
            section.normalized_edit.returnPressed.connect(lambda f=field: self._on_add(f))
            self._sections[field] = section
            root.addWidget(section)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)
        root.addStretch()

    def section(self, field: str) -> _MappingSection:
        return self._sections[field]

    def reload(self) -> None:
        """保存内容を読み直して表示する（移行後などに呼ぶ）。"""
        self._store.reload()
        try:
            for field, section in self._sections.items():
                self._populate(section, field, self._store.mappings(field))
        except (OSError, ValueError) as exc:
            self._show_status(f"自動補完の読み込みに失敗しました。{exc}", error=True)
            return
        self._show_status(f"保存先: {self._store.path}")

    def _populate(self, section: _MappingSection, field: str, mapping: dict[str, str]) -> None:
        table = section.table
        table.setRowCount(0)
        for variant, normalized in sorted(mapping.items()):
            row = table.rowCount()
            table.insertRow(row)
            for col, value in enumerate((variant, normalized)):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                table.setItem(row, col, item)
            del_btn = QPushButton("削除")
            del_btn.setProperty("danger", "true")
            del_btn.clicked.connect(lambda checked=False, f=field, v=variant: self._on_remove(f, v))
            table.setCellWidget(row, _DELETE_COL, del_btn)

    def _on_add(self, field: str) -> None:
        section = self._sections[field]
        variant = section.variant_edit.text()
        normalized = section.normalized_edit.text()
        try:
            self._store.add_mapping(field, variant, normalized)
        except (OSError, ValueError) as exc:
            self._show_status(f"登録できませんでした。{exc}", error=True)
            return
        section.variant_edit.clear()
        section.normalized_edit.clear()
        self._after_change()

    def _on_remove(self, field: str, variant: str) -> None:
        try:
            self._store.remove_mapping(field, variant)
        except (OSError, ValueError) as exc:
            self._show_status(f"削除できませんでした。{exc}", error=True)
            return
        self._after_change()

    def _after_change(self) -> None:
        for field, section in self._sections.items():
            self._populate(section, field, self._store.mappings(field))
        self._show_status(f"保存しました（保存先: {self._store.path}）")
        self.changed.emit()

    def _show_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: #D32F2F;" if error else "color: #616161;")


def _divider() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFrameShadow(QFrame.Shadow.Sunken)
    return line
