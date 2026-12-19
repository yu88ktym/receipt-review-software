from __future__ import annotations

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QPushButton, QLabel, QHeaderView, QStackedWidget,
)
from PySide6.QtCore import Qt, Signal
from app.api.errors import describe_api_error
from app.shared.config import theme
from app.shared.config.status_colors import apply_row_colors
from app.shared.config.settings_io import load_settings
from app.shared.models.types import ImageMeta
from app.shared.ui.dup_roles import build_dup_maps, dup_role_key, dup_role_label
from app.shared.ui.formatters import image_meta_to_row
from app.shared.ui.tasks import TaskRunner
from app.shared.ui.widgets.tile_view import TileView

_HEADERS = ["レシートID", "アップロード日", "購入日", "合計金額", "店名", "支払方法", "ステータス/重要", "親子", "操作"]

# ステータス値が格納される列インデックス
_STATUS_COL = 6
_DUP_COL = 7
_ACTION_COL = 8
_DEFAULT_PAGE_SIZE = 50


class TabList(QWidget):
    """一覧タブ。ReceiptsService を通じて取得した実データをテーブルに表示する。

    テキスト表示（テーブル）とサムネイル表示（タイルビュー）を切り替え可能。
    """

    detail_requested = Signal(dict)
    view_mode_changed = Signal(bool)  # True = タイル表示, False = テキスト表示

    def __init__(self, service=None, runner: TaskRunner | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._runner = runner or TaskRunner(self)
        self._load_seq = 0
        self._page = 1
        self._page_items: list[ImageMeta] = []
        self._total = 0
        self._num_pages = 1
        self._loaded = False
        self._filters: dict = {}
        self._tile_mode = False
        self._child_to_parent: dict[str, str] = {}
        self._parent_to_children: dict[str, list[str]] = {}
        self._build_ui()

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
        self.refresh_btn.clicked.connect(self._on_refresh)
        toolbar.addWidget(self.refresh_btn)

        root.addLayout(toolbar)

        # スタック（テキスト表示 / サムネイル表示）
        self._stacked = QStackedWidget()

        # インデックス 0: テーブル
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
        self._stacked.addWidget(self.table)

        # インデックス 1: タイルビュー
        self.tile_view = TileView()
        self.tile_view.item_clicked.connect(lambda d: self.detail_requested.emit(d))
        self._stacked.addWidget(self.tile_view)

        root.addWidget(self._stacked)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #D32F2F; font-size: 9pt;")
        self.status_label.setVisible(False)
        root.addWidget(self.status_label)

        # ページネーション
        pager = QHBoxLayout()
        self.prev_btn = QPushButton("◀ 前へ")
        self.prev_btn.setProperty("flat", "true")
        self.prev_btn.clicked.connect(self._prev_page)
        self.page_label = QLabel()
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.next_btn = QPushButton("次へ ▶")
        self.next_btn.setProperty("flat", "true")
        self.next_btn.clicked.connect(self._next_page)

        pager.addStretch()
        pager.addWidget(self.prev_btn)
        pager.addWidget(self.page_label)
        pager.addWidget(self.next_btn)
        pager.addStretch()
        root.addLayout(pager)

        self._update_pager()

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
            self._populate_tiles(self._page_items)
        else:
            self._stacked.setCurrentIndex(0)
            self.view_toggle_btn.setText("サムネイル表示")

    # ------------------------------------------------------------------
    # データ取得
    # ------------------------------------------------------------------

    def load_data(self, filters: dict | None = None, *, force_refresh: bool = False) -> None:
        """サービス層からデータを取得してテーブルを更新する。

        filters にサイドバーからのフィルタ辞書を渡すと保存して次回以降も使用し、1ページ目へ戻る。
        """
        if filters is not None:
            self._filters = filters
            self._page = 1
        self._load_page(self._page, force_refresh=force_refresh)

    def _load_page(self, page: int, *, force_refresh: bool = False) -> None:
        """API から指定ページをバックグラウンドで取得する（ページング・絞り込みは API 側で行う）。"""
        if self._service is None:
            return
        self._load_seq += 1
        seq = self._load_seq
        filters = dict(self._filters)
        page_size = int(filters.get("page_size") or _DEFAULT_PAGE_SIZE)
        self._runner.submit(
            lambda: self._service.fetch_page(filters, page=page, page_size=page_size, force_refresh=force_refresh),
            on_success=lambda result: self._on_page_loaded(seq, page, result, force_refresh),
            on_error=lambda exc: self._on_load_failed(seq, exc),
            label="一覧の取得",
        )

    def _on_page_loaded(self, seq: int, page: int, result, force_refresh: bool) -> None:
        if seq != self._load_seq:
            return
        if not result.items and result.total and page > result.num_pages:
            # 件数が減って現在ページが範囲外になった場合は最終ページを取り直す
            self._load_page(result.num_pages, force_refresh=force_refresh)
            return
        self.status_label.setVisible(False)
        self._page = page
        self._page_items = result.items
        self._total = result.total
        self._loaded = True
        self._num_pages = result.num_pages
        self._populate()

    def _on_load_failed(self, seq: int, exc: BaseException) -> None:
        if seq != self._load_seq:
            return
        # 通信失敗は空の一覧として扱わず、直前の表示を残したままエラーを示す
        self.status_label.setText(f"データの取得に失敗しました。{describe_api_error(exc)}")
        self.status_label.setVisible(True)

    def refresh(self) -> None:
        """現在の条件・ページを ETag 付きで再検証する（外部からも呼び出し可能）。"""
        self.load_data(force_refresh=True)

    def _on_refresh(self) -> None:
        """更新ボタン押下時にキャッシュをクリアして再読み込みする。"""
        self.refresh()

    # ------------------------------------------------------------------
    # 表示更新
    # ------------------------------------------------------------------

    def _populate(self) -> None:
        """現在ページのデータをアクティブなビューに描画する。"""
        # 親子表示は現在ページ内の関係のみ（全件の関係は Dups タブで確認する）
        self._child_to_parent, self._parent_to_children = build_dup_maps(self._page_items)
        page_items = self._page_items
        self._populate_table(page_items)
        if self._tile_mode:
            self._populate_tiles(page_items)
        self._update_pager()

    def _populate_table(self, page_items: list[ImageMeta]) -> None:
        """テーブルビューを更新する。"""
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)

        for item in page_items:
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
            detail_btn.clicked.connect(lambda checked, d=item: self._on_detail(d))
            self.table.setCellWidget(row, _ACTION_COL, detail_btn)
        apply_row_colors(self.table, _STATUS_COL)
        self.table.setSortingEnabled(True)

    def _populate_tiles(self, page_items: list[ImageMeta]) -> None:
        """タイルビューを更新する。"""
        tile_data = [
            {
                "image_id": meta.get("image_id", "—"),
                "created_at": meta.get("created_at", "—"),
                "status": meta.get("status", ""),
                "dup_role": dup_role_key(meta, self._child_to_parent, self._parent_to_children),
            }
            for meta in page_items
        ]
        settings = load_settings()
        tile_w = settings.get("thumbnail_tile_width", 160)
        tile_h = settings.get("thumbnail_tile_height", 200)
        self.tile_view.set_items(tile_data, self._service, tile_w, tile_h)

    def _on_detail(self, item: ImageMeta) -> None:
        self.detail_requested.emit(dict(item))

    def _prev_page(self) -> None:
        if self._page > 1:
            self._load_page(self._page - 1)

    def _next_page(self) -> None:
        if self._page < self._num_pages:
            self._load_page(self._page + 1)

    def _update_pager(self) -> None:
        if not self._loaded:
            # 未接続・取得前を「0件」と区別する
            self.page_label.setText("未取得")
        else:
            self.page_label.setText(f"ページ {self._page} / {self._num_pages}（全 {self._total} 件）")
        self.prev_btn.setEnabled(self._page > 1)
        self.next_btn.setEnabled(self._page < self._num_pages)
