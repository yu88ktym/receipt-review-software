"""品質確認タブ。一覧APIから品質レベルで絞り込んだ画像を表示し、手動品質を登録する。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.api.errors import describe_api_error
from app.features.quality.service import (
    DEFAULT_QUALITY_FILTER,
    QUALITY_LEVELS,
    QualityService,
    can_update_quality,
)
from app.shared.config import theme
from app.shared.config.settings_io import load_settings
from app.shared.config.status_colors import apply_row_colors
from app.shared.models.types import ImageMeta
from app.shared.ui.formatters import format_display_date
from app.shared.ui.tasks import TaskRunner
from app.shared.ui.widgets.tile_view import TileView

_HEADERS = ["画像ID", "アップロード日時", "ステータス", "品質", "重複", "ゴミ箱", "操作"]
_STATUS_COL = 2
_ACTION_COL = len(_HEADERS) - 1
_ALL = "すべて"
_DEFAULT_PAGE_SIZE = 50


class TabQuality(QWidget):
    detail_requested = Signal(dict)
    view_mode_changed = Signal(bool)  # True = タイル表示, False = テキスト表示
    quality_updated = Signal(str)  # image_id

    def __init__(
        self,
        quality: QualityService | None = None,
        runner: TaskRunner | None = None,
        *,
        image_source=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._quality = quality
        self._runner = runner or TaskRunner(self)
        self._image_source = image_source
        self._items: list[ImageMeta] = []
        self._page = 1
        self._num_pages = 1
        self._total = 0
        self._loaded = False
        self._load_seq = 0
        self._target: ImageMeta | None = None
        self._tile_mode = False
        self._build_ui()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        root.setSpacing(theme.MARGIN)

        filter_row = QHBoxLayout()
        self.view_toggle_btn = QPushButton("サムネイル表示")
        self.view_toggle_btn.setProperty("flat", "true")
        self.view_toggle_btn.clicked.connect(self._toggle_view)
        filter_row.addWidget(self.view_toggle_btn)

        filter_row.addWidget(QLabel("品質レベルフィルター"))
        self.quality_filter = QComboBox()
        self.quality_filter.addItems([_ALL, *QUALITY_LEVELS])
        self.quality_filter.setCurrentText(DEFAULT_QUALITY_FILTER)
        self.quality_filter.currentTextChanged.connect(lambda _text: self.load_data(reset_page=True))
        filter_row.addWidget(self.quality_filter)
        filter_row.addStretch()
        self.refresh_btn = QPushButton("更新")
        self.refresh_btn.clicked.connect(self.refresh)
        filter_row.addWidget(self.refresh_btn)
        root.addLayout(filter_row)

        self._stacked = QStackedWidget()
        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(_ACTION_COL, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(_ACTION_COL, 160)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._stacked.addWidget(self.table)

        self.tile_view = TileView()
        self.tile_view.item_clicked.connect(lambda d: self._open_qa_by_id(str(d.get("image_id") or "")))
        self._stacked.addWidget(self.tile_view)
        root.addWidget(self._stacked, stretch=1)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #D32F2F;")
        self.status_label.setVisible(False)
        root.addWidget(self.status_label)

        self.notice_label = QLabel()
        self.notice_label.setWordWrap(True)
        root.addWidget(self.notice_label)

        pager = QHBoxLayout()
        self.prev_btn = QPushButton("◀ 前へ")
        self.prev_btn.setProperty("flat", "true")
        self.prev_btn.clicked.connect(lambda: self._load_page(self._page - 1))
        self.page_label = QLabel()
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.next_btn = QPushButton("次へ ▶")
        self.next_btn.setProperty("flat", "true")
        self.next_btn.clicked.connect(lambda: self._load_page(self._page + 1))
        pager.addStretch()
        pager.addWidget(self.prev_btn)
        pager.addWidget(self.page_label)
        pager.addWidget(self.next_btn)
        pager.addStretch()
        root.addLayout(pager)

        root.addWidget(self._build_qa_group())
        self._update_pager()

    def _build_qa_group(self) -> QGroupBox:
        self.qa_group = QGroupBox("品質確認")
        self.qa_group.setVisible(False)
        layout = QVBoxLayout(self.qa_group)
        layout.setSpacing(theme.MARGIN)

        self.qa_target_lbl = QLabel()
        self.qa_target_lbl.setWordWrap(True)
        layout.addWidget(self.qa_target_lbl)

        self.chk_not_receipt = QCheckBox("レシートとして認識できない")
        self.chk_illegible = QCheckBox("文字が判読できない")
        layout.addWidget(self.chk_not_receipt)
        layout.addWidget(self.chk_illegible)

        hint = QLabel("チェックした項目が「問題あり」として登録されます（どちらかにチェック → LOW、なし → NO_PROBLEM）。")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QHBoxLayout()
        self.qa_save_btn = QPushButton("品質を確定")
        self.qa_save_btn.clicked.connect(self._on_save_quality)
        self.qa_cancel_btn = QPushButton("閉じる")
        self.qa_cancel_btn.setProperty("flat", "true")
        self.qa_cancel_btn.clicked.connect(self.close_qa)
        buttons.addWidget(self.qa_save_btn)
        buttons.addWidget(self.qa_cancel_btn)
        buttons.addStretch()
        layout.addLayout(buttons)

        self.qa_status_lbl = QLabel()
        self.qa_status_lbl.setWordWrap(True)
        layout.addWidget(self.qa_status_lbl)
        return self.qa_group

    # ------------------------------------------------------------------
    # 表示切り替え
    # ------------------------------------------------------------------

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

    @property
    def quality_level(self) -> str | None:
        text = self.quality_filter.currentText()
        return None if text == _ALL else text

    def load_data(self, *, reset_page: bool = False, force_refresh: bool = False) -> None:
        if reset_page:
            self._page = 1
        self._load_page(self._page, force_refresh=force_refresh)

    def refresh(self) -> None:
        self.load_data(force_refresh=True)

    def _load_page(self, page: int, *, force_refresh: bool = False) -> None:
        if self._quality is None:
            return
        page = max(1, page)
        self._load_seq += 1
        seq = self._load_seq
        level = self.quality_level
        page_size = int(load_settings().get("page_size") or _DEFAULT_PAGE_SIZE)
        self._runner.submit(
            lambda: self._quality.fetch_page(level, page=page, page_size=page_size, force_refresh=force_refresh),
            on_success=lambda result: self._on_loaded(seq, page, result, force_refresh),
            on_error=lambda exc: self._on_load_failed(seq, exc),
            label="品質一覧の取得",
        )

    def _on_loaded(self, seq: int, page: int, result, force_refresh: bool) -> None:
        if seq != self._load_seq:
            return
        if not result.items and result.total and page > result.num_pages:
            self._load_page(result.num_pages, force_refresh=force_refresh)
            return
        self.status_label.setVisible(False)
        self._page = page
        self._items = list(result.items)
        self._total = result.total
        self._loaded = True
        self._num_pages = result.num_pages
        self._populate()
        if self._target is not None:
            # 再取得後の値で品質確認パネルを更新する（一覧から外れたら閉じる）
            self._open_qa_by_id(str(self._target.get("image_id") or ""), keep_inputs=True)

    def _on_load_failed(self, seq: int, exc: BaseException) -> None:
        if seq != self._load_seq:
            return
        self.status_label.setText(f"品質一覧の取得に失敗しました。{describe_api_error(exc)}")
        self.status_label.setVisible(True)

    # ------------------------------------------------------------------
    # 表示
    # ------------------------------------------------------------------

    def _populate(self) -> None:
        self.table.setRowCount(0)
        for item in self._items:
            row = self.table.rowCount()
            self.table.insertRow(row)
            status = str(item.get("status") or "")
            duplicate_of = item.get("duplicate_of")
            values = [
                str(item.get("image_id") or "—"),
                format_display_date(item.get("created_at")),
                status,
                str(item.get("quality_level") or "UNKNOWN"),
                f"重複: {duplicate_of}" if duplicate_of else "—",
                "🗑" if status == "DROPPED" else "—",
            ]
            for col, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, col, cell)
            self.table.setCellWidget(row, _ACTION_COL, self._row_actions(item))
        apply_row_colors(self.table, _STATUS_COL)
        if self._tile_mode:
            self._populate_tiles()
        self._update_pager()

    def _row_actions(self, item: ImageMeta) -> QWidget:
        ops = QWidget()
        layout = QHBoxLayout(ops)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(4)
        detail_btn = QPushButton("詳細")
        detail_btn.clicked.connect(lambda checked=False, d=item: self.detail_requested.emit(dict(d)))
        qa_btn = QPushButton("品質確認")
        image_id = str(item.get("image_id") or "")
        qa_btn.clicked.connect(lambda checked=False, i=image_id: self._toggle_qa(i))
        layout.addWidget(detail_btn)
        layout.addWidget(qa_btn)
        return ops

    def _populate_tiles(self) -> None:
        tile_data = [
            {
                "image_id": item.get("image_id", "—"),
                "created_at": item.get("created_at", "—"),
                "status": item.get("status", ""),
            }
            for item in self._items
        ]
        settings = load_settings()
        tile_w = settings.get("thumbnail_tile_width", 160)
        tile_h = settings.get("thumbnail_tile_height", 200)
        self.tile_view.set_items(tile_data, self._image_source, tile_w, tile_h)

    def _update_pager(self) -> None:
        if not self._loaded:
            self.page_label.setText("未取得")
        else:
            self.page_label.setText(f"ページ {self._page} / {self._num_pages}（全 {self._total} 件）")
        self.prev_btn.setEnabled(self._page > 1)
        self.next_btn.setEnabled(self._page < self._num_pages)

    # ------------------------------------------------------------------
    # 品質確認パネル
    # ------------------------------------------------------------------

    def _find(self, image_id: str) -> ImageMeta | None:
        return next((i for i in self._items if str(i.get("image_id") or "") == image_id), None)

    def _toggle_qa(self, image_id: str) -> None:
        if self._target is not None and str(self._target.get("image_id")) == image_id and self.qa_group.isVisible():
            self.close_qa()
        else:
            self._open_qa_by_id(image_id)

    def _open_qa_by_id(self, image_id: str, *, keep_inputs: bool = False) -> None:
        item = self._find(image_id)
        if item is None:
            self.close_qa()
            return
        changed_target = self._target is None or str(self._target.get("image_id")) != image_id
        self._target = item
        status = str(item.get("status") or "")
        level = str(item.get("quality_level") or "UNKNOWN")
        self.qa_target_lbl.setText(f"対象: {image_id}\nステータス: {status} ／ 現在の品質: {level}")
        if changed_target or not keep_inputs:
            # 一覧APIは手動判定の現在値を返さないため、未選択から入力する
            self.chk_not_receipt.setChecked(False)
            self.chk_illegible.setChecked(False)
            self.qa_status_lbl.clear()
        editable = can_update_quality(status)
        self.chk_not_receipt.setEnabled(editable)
        self.chk_illegible.setEnabled(editable)
        self.qa_save_btn.setEnabled(editable)
        if not editable:
            self.qa_status_lbl.setText("確定済みの画像は品質を変更できません。")
        self.qa_group.setVisible(True)

    def close_qa(self) -> None:
        self._target = None
        self.qa_group.setVisible(False)

    def _on_save_quality(self) -> None:
        if self._quality is None or self._target is None:
            return
        image_id = str(self._target.get("image_id") or "")
        not_receipt = self.chk_not_receipt.isChecked()
        illegible = self.chk_illegible.isChecked()
        self.qa_save_btn.setEnabled(False)
        self.qa_status_lbl.setText("送信中…")
        self.notice_label.clear()
        self._runner.submit(
            lambda: self._quality.update(image_id, not_receipt=not_receipt, illegible=illegible),
            on_success=lambda _result: self._on_quality_saved(image_id),
            on_error=self._on_quality_failed,
            on_finished=lambda: self.qa_save_btn.setEnabled(
                self._target is not None and can_update_quality(str(self._target.get("status") or ""))
            ),
            label="品質の更新",
        )

    def _on_quality_saved(self, image_id: str) -> None:
        message = f"{image_id}: 品質を更新しました。"
        self.qa_status_lbl.setText(message)
        # 再取得で対象が絞り込みから外れてパネルが閉じても結果が分かるようにする
        self.notice_label.setText(message)
        self.quality_updated.emit(image_id)
        self.refresh()

    def _on_quality_failed(self, exc: BaseException) -> None:
        self.qa_status_lbl.setText(f"品質を更新できませんでした。{describe_api_error(exc)}")
