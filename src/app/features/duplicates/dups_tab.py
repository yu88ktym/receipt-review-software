from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QPushButton, QLabel, QLineEdit, QHeaderView, QGroupBox, QFormLayout,
    QFrame, QStackedWidget, QMessageBox,
)
from PySide6.QtCore import Qt, Signal
from app.shared.config import theme
from app.shared.config.status_colors import apply_row_colors
from app.shared.config.settings_io import load_settings
from app.shared.models.types import ImageMeta
from app.api.errors import describe_api_error
from app.features.duplicates.service import plan_unset
from app.shared.ui.dup_roles import build_dup_maps
from app.shared.ui.tasks import TaskRunner
from app.shared.ui.widgets.tile_view import DupsTileView

_HEADERS = ["レシートID", "アップロード日", "ステータス", "親子関係", "詳細", "解除"]
_STATUS_COL = 2
_DUP_COL = 3


class TabDups(QWidget):
    detail_requested = Signal(dict)
    list_refresh_needed = Signal()
    view_mode_changed = Signal(bool)  # True = タイル表示, False = テキスト表示

    def __init__(
        self,
        service=None,
        duplicates=None,
        runner: TaskRunner | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._duplicates = duplicates
        self._runner = runner or TaskRunner(self)
        self._tile_mode = False
        self._all_items: list[ImageMeta] = []
        # 親→子リスト / 子→親 マッピング（ボタン操作判定用）
        self._parent_children: dict[str, list[str]] = {}
        self._child_parent: dict[str, str] = {}
        self._load_seq = 0
        self._busy = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        root.setSpacing(theme.MARGIN)

        # ツールバー（切り替えボタン + 更新ボタン）
        toolbar = QHBoxLayout()
        dup_label = QLabel("重複候補一覧")
        dup_label.setProperty("heading", "true")
        toolbar.addWidget(dup_label)
        toolbar.addStretch()
        self.view_toggle_btn = QPushButton("サムネイル表示")
        self.view_toggle_btn.setProperty("flat", "true")
        self.view_toggle_btn.clicked.connect(self._toggle_view)
        toolbar.addWidget(self.view_toggle_btn)
        self.refresh_btn = QPushButton("更新")
        self.refresh_btn.clicked.connect(self.refresh)
        toolbar.addWidget(self.refresh_btn)
        root.addLayout(toolbar)

        # スタック（テキスト / サムネイル）
        self._stacked = QStackedWidget()

        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(4, 70)
        self.table.setColumnWidth(5, 70)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSortIndicatorShown(True)
        self._stacked.addWidget(self.table)

        self.dup_tile_view = DupsTileView()
        self.dup_tile_view.tile_clicked.connect(self._on_tile_clicked)
        self.dup_tile_view.tile_left_double_clicked.connect(self._on_tile_left_double_clicked)
        self.dup_tile_view.tile_right_double_clicked.connect(self._on_tile_right_double_clicked)
        self._stacked.addWidget(self.dup_tile_view)

        root.addWidget(self._stacked)

        root.addWidget(_divider())

        # 操作フォームを横並びに配置
        forms_row = QHBoxLayout()
        forms_row.setSpacing(theme.MARGIN)

        # 重複設定フォーム
        set_group = QGroupBox("重複設定")
        set_form = QFormLayout(set_group)
        set_form.setSpacing(theme.MARGIN)

        self.dup_parent_edit = QLineEdit()
        self.dup_parent_edit.setPlaceholderText("例: R-0001")
        set_form.addRow("親画像ID（左Wクリック）", self.dup_parent_edit)

        self.dup_target_edit = QLineEdit()
        self.dup_target_edit.setPlaceholderText("例: R-0002")
        set_form.addRow("子画像ID（右Wクリック）", self.dup_target_edit)

        self.set_dup_btn = QPushButton("重複を設定")
        self.set_dup_btn.clicked.connect(self._on_set_duplicate)
        set_form.addRow(self.set_dup_btn)

        self.set_msg_label = QLabel()
        self.set_msg_label.setWordWrap(True)
        set_form.addRow(self.set_msg_label)

        set_policy_label = QLabel(
            "【条件】\n"
            "・子と親のIDが異なること\n"
            "・子がすでに親を持っていないこと\n"
            "・親がすでに他の親を持っていないこと"
        )
        set_policy_label.setStyleSheet("color: #666666; font-size: 8pt;")
        set_policy_label.setWordWrap(True)
        set_form.addRow(set_policy_label)

        forms_row.addWidget(set_group)

        # 親子逆転フォーム
        swap_group = QGroupBox("親子逆転")
        swap_form = QFormLayout(swap_group)
        swap_form.setSpacing(theme.MARGIN)

        self.new_parent_edit = QLineEdit()
        self.new_parent_edit.setPlaceholderText("新親画像ID")
        swap_form.addRow("新親画像ID（右Wクリック）", self.new_parent_edit)

        self.old_parent_edit = QLineEdit()
        self.old_parent_edit.setPlaceholderText("旧親画像ID")
        swap_form.addRow("旧親画像ID（左Wクリック）", self.old_parent_edit)

        self.swap_btn = QPushButton("親子を逆転")
        self.swap_btn.clicked.connect(self._on_reverse_parent)
        swap_form.addRow(self.swap_btn)

        self.swap_msg_label = QLabel()
        self.swap_msg_label.setWordWrap(True)
        swap_form.addRow(self.swap_msg_label)

        swap_policy_label = QLabel(
            "【条件】\n"
            "・新親と旧親のIDが異なること\n"
            "・新親は現在の旧親の子であること\n"
            "・旧親は子を持つ親であること（他の親を持たない）"
        )
        swap_policy_label.setStyleSheet("color: #666666; font-size: 8pt;")
        swap_policy_label.setWordWrap(True)
        swap_form.addRow(swap_policy_label)

        forms_row.addWidget(swap_group)

        # 親子解除フォーム
        unset_group = QGroupBox("親子解除")
        unset_form = QFormLayout(unset_group)
        unset_form.setSpacing(theme.MARGIN)

        self.unset_id_edit = QLineEdit()
        self.unset_id_edit.setPlaceholderText("画像ID（親または子）")
        unset_form.addRow("画像ID", self.unset_id_edit)

        self.unset_btn = QPushButton("親子を解除")
        self.unset_btn.setProperty("danger", "true")
        self.unset_btn.clicked.connect(self._on_unset_duplicate)
        unset_form.addRow(self.unset_btn)

        self.unset_msg_label = QLabel()
        self.unset_msg_label.setWordWrap(True)
        unset_form.addRow(self.unset_msg_label)

        forms_row.addWidget(unset_group)

        root.addLayout(forms_row)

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

    def load_data(self) -> None:
        """全レシートをバックグラウンドで取得して親子マッピングを構築する。"""
        if self._service is None:
            return
        self._load_seq += 1
        seq = self._load_seq
        # 親子関係は全ページを見ないと判定できないため全件取得する
        self._runner.submit(
            lambda: self._service.fetch_all(force_refresh=True),
            on_success=lambda items: self._on_loaded(seq, items),
            on_error=lambda exc: self._on_load_failed(seq, exc),
            label="Dups の一覧取得",
        )

    def refresh(self) -> None:
        """一覧を ETag 付きで再検証する。"""
        self.load_data()

    def _on_loaded(self, seq: int, items: list[ImageMeta]) -> None:
        if seq != self._load_seq:
            return
        self._all_items = items
        self._build_maps()
        self._populate()

    def _on_load_failed(self, seq: int, exc: BaseException) -> None:
        if seq != self._load_seq:
            return
        self._show_message(self.set_msg_label, f"データ取得エラー: {describe_api_error(exc)}", error=True)

    def _build_maps(self) -> None:
        """_all_items から親子マッピングを再構築する。"""
        self._child_parent, self._parent_children = build_dup_maps(self._all_items)

    # ------------------------------------------------------------------
    # 表示更新
    # ------------------------------------------------------------------

    def _populate(self) -> None:
        self._populate_table()
        if self._tile_mode:
            self._populate_tiles()

    def _populate_table(self) -> None:
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        item_map = {str(i["image_id"]): i for i in self._all_items}

        for item in self._all_items:
            image_id = str(item.get("image_id") or "")
            row = self.table.rowCount()
            self.table.insertRow(row)

            self.table.setItem(row, 0, _centered_item(image_id))
            self.table.setItem(row, 1, _centered_item(str(item.get("created_at") or "—")))
            self.table.setItem(row, 2, _centered_item(str(item.get("status") or "—")))
            self.table.setItem(row, 3, _centered_item(_dup_relation_label(image_id, self._parent_children, self._child_parent)))

            detail_btn = QPushButton("詳細")
            detail_btn.clicked.connect(
                lambda checked, d=item: self.detail_requested.emit(dict(d))
            )
            self.table.setCellWidget(row, 4, detail_btn)

            # 解除ボタンは親子関係がある場合のみ設定
            if image_id in self._child_parent:
                parent_id = self._child_parent[image_id]
                release_btn = QPushButton("解除")
                release_btn.setProperty("flat", "true")
                release_btn.clicked.connect(
                    lambda checked, cid=image_id, pid=parent_id: self._unset_child(cid, pid)
                )
                self.table.setCellWidget(row, 5, release_btn)

        apply_row_colors(self.table, _STATUS_COL)
        self.table.setSortingEnabled(True)

    def _populate_tiles(self) -> None:
        """DupsTileView に全画像をグループとして渡す。"""
        item_map = {str(i["image_id"]): i for i in self._all_items}
        already_in_group: set[str] = set(self._child_parent.keys()) | set(self._parent_children.keys())

        groups = []
        # 親子グループ（接続線あり）
        for parent_id, child_ids in self._parent_children.items():
            parent_item = {**item_map.get(parent_id, {"image_id": parent_id, "created_at": "—", "status": ""}), "dup_role": "parent"}
            children = [
                {**item_map.get(cid, {"image_id": cid, "created_at": "—", "status": ""}), "dup_role": "child"}
                for cid in child_ids
            ]
            groups.append({"parent": parent_item, "children": children})

        # スタンドアロン画像（親子関係なし）
        for item in self._all_items:
            iid = str(item.get("image_id") or "")
            if iid not in already_in_group:
                groups.append({"parent": item, "children": []})

        settings = load_settings()
        tile_w = settings.get("thumbnail_tile_width", 160)
        tile_h = settings.get("thumbnail_tile_height", 200)
        self.dup_tile_view.set_groups(groups, self._service, tile_w, tile_h)

    # ------------------------------------------------------------------
    # タイルクリックハンドラ
    # ------------------------------------------------------------------

    def _on_tile_clicked(self, data: dict) -> None:
        """シングルクリック: 詳細表示。"""
        self.detail_requested.emit(data)

    def _on_tile_left_double_clicked(self, data: dict) -> None:
        """左列（親タイル側）ダブルクリック: 親画像IDをフォームに設定。"""
        image_id = str(data.get("image_id") or "")
        self.dup_parent_edit.setText(image_id)
        self.old_parent_edit.setText(image_id)
        self.unset_id_edit.setText(image_id)
        self.detail_requested.emit(data)

    def _on_tile_right_double_clicked(self, data: dict) -> None:
        """右列（子タイル側）ダブルクリック: 子画像IDをフォームに設定。"""
        image_id = str(data.get("image_id") or "")
        self.dup_target_edit.setText(image_id)
        self.new_parent_edit.setText(image_id)
        self.unset_id_edit.setText(image_id)
        self.detail_requested.emit(data)

    # ------------------------------------------------------------------
    # ボタン操作
    # ------------------------------------------------------------------

    def _on_set_duplicate(self) -> None:
        """重複を設定ボタン押下。"""
        child_id = self.dup_target_edit.text().strip()
        parent_id = self.dup_parent_edit.text().strip()
        if not child_id or not parent_id:
            self._show_message(self.set_msg_label, "子画像IDと親画像IDを入力してください。", error=True)
            return
        self._run_action(
            lambda: self._duplicates.set_duplicate(child_id, parent_id),
            label=self.set_msg_label,
            error_prefix="設定エラー",
            success_text="重複を設定しました。",
        )

    def _on_reverse_parent(self) -> None:
        """親子を逆転ボタン押下。"""
        old_parent = self.old_parent_edit.text().strip()
        new_parent = self.new_parent_edit.text().strip()
        if not old_parent or not new_parent:
            self._show_message(self.swap_msg_label, "旧親画像IDと新親画像IDを入力してください。", error=True)
            return

        def swap_fields() -> None:
            # 逆転成功後、フィールドの値を入れ替える（再度押下で元に戻せるようにする）
            self.old_parent_edit.setText(new_parent)
            self.new_parent_edit.setText(old_parent)

        self._run_action(
            lambda: self._duplicates.reverse_parent(old_parent, new_parent),
            label=self.swap_msg_label,
            error_prefix="逆転エラー",
            success_text="親子を逆転しました。",
            on_success=swap_fields,
        )

    def _on_unset_duplicate(self) -> None:
        """親子を解除ボタン押下。"""
        image_id = self.unset_id_edit.text().strip()
        if not image_id:
            self._show_message(self.unset_msg_label, "画像IDを入力してください。", error=True)
            return
        pairs = plan_unset(image_id, self._parent_children, self._child_parent)
        if not pairs:
            self._show_message(self.unset_msg_label, "指定されたIDは親子関係に存在しません。", error=True)
            return
        if len(pairs) > 1:
            reply = QMessageBox.question(
                self,
                "確認",
                f"複数の関係（{len(pairs)}件）が削除されます。よろしいですか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._run_action(
            lambda: self._duplicates.unset(pairs),
            label=self.unset_msg_label,
            error_prefix="解除エラー",
            success_text="親子関係を解除しました。",
        )

    def _unset_child(self, child_id: str, parent_id: str) -> None:
        """テーブルの解除ボタンから直接解除する。"""
        self._run_action(
            lambda: self._duplicates.unset([(child_id, parent_id)]),
            label=self.unset_msg_label,
            error_prefix="解除エラー",
            success_text="親子関係を解除しました。",
        )

    def _run_action(self, fn, *, label: QLabel, error_prefix: str, success_text: str, on_success=None) -> None:
        """更新操作をバックグラウンドで実行し、結果をラベルへ表示して再取得する。"""
        if self._duplicates is None or self._busy:
            return
        self._set_busy(True)

        def succeeded(_result) -> None:
            self._show_message(label, success_text, error=False)
            if on_success is not None:
                on_success()
            self.list_refresh_needed.emit()
            self.refresh()

        self._runner.submit(
            fn,
            on_success=succeeded,
            on_error=lambda exc: self._show_message(label, f"{error_prefix}\n{describe_api_error(exc)}", error=True),
            on_finished=lambda: self._set_busy(False),
            label=error_prefix.replace("エラー", "") + "（重複）",
        )

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for btn in (self.set_dup_btn, self.swap_btn, self.unset_btn):
            btn.setEnabled(not busy)

    # ------------------------------------------------------------------
    # ユーティリティ
    # ------------------------------------------------------------------

    @staticmethod
    def _show_message(label: QLabel, text: str, *, error: bool = False) -> None:
        label.setText(text)
        color = "#D32F2F" if error else "#388E3C"
        label.setStyleSheet(f"color: {color}; font-size: 9pt;")


def _centered_item(text: str) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    return item


def _dup_relation_label(
    image_id: str,
    parent_to_children: dict[str, list[str]],
    child_to_parent: dict[str, str],
) -> str:
    """テーブルの「親子関係」セルに表示するラベル文字列を返す。"""
    if image_id in parent_to_children:
        n = len(parent_to_children[image_id])
        return f"👑 親（子{n}枚）"
    if image_id in child_to_parent:
        return f"🔗 子"
    return "—"


def _divider() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFrameShadow(QFrame.Shadow.Sunken)
    return line
