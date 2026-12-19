"""メインウィンドウ。画面・タブの配置と、機能同士のシグナル接続だけを担当する。"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QHBoxLayout, QTabWidget, QSplitter, QApplication, QMessageBox,
    QLabel, QPushButton,
)
from PySide6.QtCore import Qt

from app.shared.config import theme
from app.shared.config import status_colors
from app.shared.config.connection import ConnectionConfig, load_connection_config
from app.shared.config.settings_io import load_settings
from app.shared.ui.tasks import TaskRunner
from app.features.receipts.filter_sidebar import Sidebar
from app.features.receipts.detail_panel import DetailPanel
from app.features.receipts.list_tab import TabList
from app.features.receipts.service import ReceiptsService
from app.features.finalization.final_edit_tab import TabFinalEdit
from app.features.finalization.service import FinalizationService
from app.features.quality.quality_tab import TabQuality
from app.features.quality.service import QualityService
from app.features.duplicates.dups_tab import TabDups
from app.features.duplicates.service import DuplicatesService
from app.features.autocomplete.autocomplete_tab import TabAutocomplete
from app.features.autocomplete.store import AutocompleteStore
from app.features.export.export_tab import TabExportCsv
from app.features.export.service import ExportService
from app.features.ingest.history import UploadHistory
from app.features.ingest.upload_tab import TabUpload
from app.features.ingest.service import IngestService
from app.features.settings.migration import LegacyDataMigrator
from app.features.settings.settings_tab import TabSettings
from app.api.errors import describe_api_error
from app.runtime.local_api import LocalApiError, LocalApiManager, create_local_api


def build_api_client(config: ConnectionConfig):
    """接続設定に応じてAPIクライアントを生成する（既定はローカルAPI）。"""
    if config.use_mock:
        from app.api.mocks import MockApiClient
        return MockApiClient()
    from app.api.client import ApiClient
    return ApiClient(config.base_url)


class MainWindow(QMainWindow):
    def __init__(
        self,
        api_client=None,
        *,
        runner: TaskRunner | None = None,
        autocomplete: AutocompleteStore | None = None,
        history: UploadHistory | None = None,
        local_api: LocalApiManager | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("Receipt Review Software")
        self.setMinimumSize(1800, 1000)
        if api_client is None:
            # 接続先を明示しない場合は利用者設定から決める（ローカルAPIの起動も担当する）
            config = load_connection_config(settings=load_settings())
            api_client = build_api_client(config)
            local_api = local_api if local_api is not None else create_local_api(config)
        self._api_client = api_client
        self._local_api = local_api
        self._local_api_starting = False
        self._shut_down = False
        self._runner = runner or TaskRunner(self)
        # 利用者ごとの保存データ（通信なし）
        self._autocomplete = autocomplete if autocomplete is not None else AutocompleteStore()
        self._history = history if history is not None else UploadHistory()
        # ローカルAPIを使うサービス
        self._service = ReceiptsService(self._api_client)  # type: ignore[arg-type]
        self._finalization = FinalizationService(self._api_client, candidates=self._autocomplete)
        self._duplicates = DuplicatesService(self._api_client)
        self._ingest = IngestService(self._api_client, history=self._history)
        self._quality = QualityService(self._service, self._api_client)
        self._export = ExportService(self._service)
        self._migrator = LegacyDataMigrator(self._autocomplete, self._history)
        self._build_ui()
        self._connect_signals()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)

        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 左サイドバー
        self.sidebar = Sidebar()
        root.addWidget(self.sidebar)

        # 中央タブ + 右パネルをスプリッターで分割
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setHandleWidth(1)

        # 中央タブ
        self.tabs = QTabWidget()
        runner = self._runner
        self._tab_list = TabList(service=self._service, runner=runner)
        self._tab_final_edit = TabFinalEdit(
            service=self._service, finalization=self._finalization,
            candidates=self._autocomplete, runner=runner,
        )
        self._tab_quality = TabQuality(quality=self._quality, runner=runner, image_source=self._service)
        self._tab_dups = TabDups(service=self._service, duplicates=self._duplicates, runner=runner)
        self._tab_autocomplete = TabAutocomplete(store=self._autocomplete)
        self._tab_export_csv = TabExportCsv(export=self._export, runner=runner)
        self._tab_upload = TabUpload(ingest=self._ingest, runner=runner)
        self._tab_settings = TabSettings(migrator=self._migrator, runner=runner)

        self.tabs.addTab(self._tab_list, "一覧")
        self.tabs.addTab(self._tab_final_edit, "確定値編集")
        self.tabs.addTab(self._tab_quality, "品質確認")
        self.tabs.addTab(self._tab_dups, "Dups")
        self.tabs.addTab(self._tab_autocomplete, "自動補完設定")
        self.tabs.addTab(self._tab_export_csv, "CSVエクスポート")
        self.tabs.addTab(self._tab_upload, "画像アップロード")
        self.tabs.addTab(self._tab_settings, "設定")

        # 右詳細パネル
        self.detail_panel = DetailPanel(service=self._service, runner=runner)
        self.detail_panel.closed.connect(self._on_detail_closed)

        self._splitter.addWidget(self.tabs)
        self._splitter.addWidget(self.detail_panel)

        # 詳細パネルの初期幅を画面全体の DETAIL_PANEL_WIDTH_PERCENT% に設定
        self._apply_splitter_sizes(theme.DETAIL_PANEL_WIDTH_PERCENT)

        root.addWidget(self._splitter, stretch=1)

        # ローカルAPIの接続状態（失敗時は再接続できるようにする）
        self.connection_label = QLabel()
        self.reconnect_btn = QPushButton("再接続")
        self.reconnect_btn.setVisible(False)
        self.reconnect_btn.clicked.connect(self.connect_local_api)
        self.statusBar().addWidget(self.connection_label, 1)
        self.statusBar().addPermanentWidget(self.reconnect_btn)

    def _connect_signals(self) -> None:
        """コンポーネント間のシグナルをすべてここで接続する。"""
        # 詳細パネルの表示要求
        self._tab_list.detail_requested.connect(self._show_detail)
        self._tab_quality.detail_requested.connect(self._show_detail)
        self._tab_final_edit.detail_requested.connect(self._show_detail)
        self._tab_dups.detail_requested.connect(self._show_detail)

        # サイドバー: 更新ボタン → 全タブリフレッシュ
        self.sidebar.refresh_btn.clicked.connect(self._refresh_data_tabs)

        # サイドバー: フィルタ変更 → 一覧更新
        self.sidebar.filter_changed.connect(self._tab_list.load_data)
        self.sidebar.filter_changed.connect(self._tab_final_edit.load_data)

        # 詳細パネル: ゴミ箱操作完了 → 一覧リフレッシュ
        self.detail_panel.list_refresh_needed.connect(self._refresh_data_tabs)
        self.detail_panel.reprocess_completed.connect(self._on_reprocess_completed)

        # 確定値編集・Dups・品質確認: 操作完了 → 一覧リフレッシュ + 詳細パネル再取得
        self._tab_final_edit.list_refresh_needed.connect(self._tab_list.refresh)
        self._tab_final_edit.list_refresh_needed.connect(self._tab_quality.refresh)
        self._tab_final_edit.list_refresh_needed.connect(self.detail_panel.reload)
        self._tab_dups.list_refresh_needed.connect(self._tab_list.refresh)
        self._tab_dups.list_refresh_needed.connect(self.detail_panel.reload)
        self._tab_quality.quality_updated.connect(self._on_quality_updated)

        # 自動補完: 編集・確定で候補が増えたら確定値編集の候補へ反映
        self._tab_autocomplete.changed.connect(self._tab_final_edit.refresh_candidates)
        self._tab_final_edit.list_refresh_needed.connect(self._tab_autocomplete.reload)

        # アップロード完了 → 全タブリフレッシュ
        self._tab_upload.upload_completed.connect(self._refresh_data_tabs)

        # 設定保存 → 画面全体リフレッシュ / 旧データ移行 → 保存データを読み直す
        self._tab_settings.settings_saved.connect(self._on_settings_saved)
        self._tab_settings.data_migrated.connect(self._on_data_migrated)

        # 表示モード同期（一方のタブで切り替えると他のタブにも反映）
        _view_mode_tabs = [
            self._tab_list, self._tab_final_edit, self._tab_quality, self._tab_dups,
        ]
        for tab in _view_mode_tabs:
            tab.view_mode_changed.connect(self._on_view_mode_changed)

    # ------------------------------------------------------------------
    # スロット
    # ------------------------------------------------------------------

    def _show_detail(self, data: dict) -> None:
        self.detail_panel.load(data)
        self.detail_panel.setVisible(True)

    def _on_detail_closed(self) -> None:
        self.detail_panel.close_image_viewer()
        self.detail_panel.setVisible(False)

    def _on_settings_saved(self, settings: dict) -> None:
        """保存された設定をアプリ全体に即時反映する。"""
        # ステータス色を更新
        if "status_colors" in settings:
            status_colors.STATUS_COLORS.update(settings["status_colors"])

        # 詳細サイドバー幅を更新
        if "detail_panel_width_percent" in settings:
            pct = settings["detail_panel_width_percent"]
            self._apply_splitter_sizes(pct)

        # スタイルシートを再適用（フォントや色の変更を反映）
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.STYLESHEET)

    def _apply_splitter_sizes(self, detail_pct: int) -> None:
        """スプリッターの幅比率を設定する。"""
        total = 1000
        detail = total * detail_pct // 100
        self._splitter.setSizes([total - detail, detail])

    def _on_view_mode_changed(self, tile_mode: bool) -> None:
        """いずれかのタブで表示モードが切り替えられたとき、他のタブにも伝播する。"""
        for tab in (self._tab_list, self._tab_final_edit, self._tab_quality, self._tab_dups):
            tab.set_tile_mode(tile_mode)

    def _refresh_data_tabs(self) -> None:
        self._tab_list.refresh()
        self._tab_final_edit.refresh()
        self._tab_quality.refresh()
        self._tab_dups.refresh()

    def _on_quality_updated(self, image_id: str) -> None:
        self._tab_list.refresh()
        self._tab_final_edit.refresh()
        if self.detail_panel.isVisible() and self.detail_panel.current_image_id == image_id:
            self.detail_panel.reload()

    def _on_data_migrated(self) -> None:
        self._tab_autocomplete.reload()
        self._tab_final_edit.refresh_candidates()
        self._tab_upload.load_history()

    def _on_reprocess_completed(self, image_id: str) -> None:
        """再OCR後、一覧API由来の最新データで詳細パネルを再描画する。"""
        if self.detail_panel.isVisible() and self.detail_panel.current_image_id == image_id:
            self.detail_panel.reload()

    # ------------------------------------------------------------------
    # 起動・終了
    # ------------------------------------------------------------------

    def start(self) -> None:
        """画面表示後にローカルAPIを準備し、初回データを読み込む（ウィンドウ生成時には通信しない）。"""
        if self._local_api is None:
            self.load_initial_data()
            return
        self.connect_local_api()

    def connect_local_api(self) -> None:
        """ローカルAPIの起動・確認をバックグラウンドで行い、成功したら一覧を読み込む。"""
        if self._local_api is None:
            return
        self.reconnect_btn.setEnabled(False)
        self.connection_label.setStyleSheet("")
        self.connection_label.setText(f"ローカルAPIを準備しています…（{self._local_api.base_url}）")
        self._local_api_starting = True
        self._runner.submit(
            self._local_api.ensure_running,
            on_success=self._on_local_api_ready,
            on_error=self._on_local_api_failed,
            label="ローカルAPIの起動",
        )

    def _on_local_api_ready(self, _status) -> None:
        self._local_api_starting = False
        self.reconnect_btn.setVisible(False)
        self.connection_label.setStyleSheet("")
        self.connection_label.setText(f"ローカルAPIに接続しました（{self._local_api.base_url}）")
        self.load_initial_data()

    def _on_local_api_failed(self, exc: BaseException) -> None:
        # 失敗してもモックやクラウドへ黙って切り替えない
        self._local_api_starting = False
        message = str(exc) if isinstance(exc, LocalApiError) else describe_api_error(exc)
        self.connection_label.setStyleSheet("color: #D32F2F;")
        self.connection_label.setText(f"ローカルAPIに接続できません。{message}")
        self.reconnect_btn.setVisible(True)
        self.reconnect_btn.setEnabled(True)

    def load_initial_data(self) -> None:
        self._tab_list.load_data()
        self._tab_final_edit.load_data()
        self._tab_quality.load_data()
        self._tab_dups.load_data()
        self._tab_upload.load_history()

    def closeEvent(self, event) -> None:
        """処理中の操作があれば確認してから終了する。"""
        if self._runner.is_busy:
            labels = "\n".join(f"・{label}" for label in self._runner.active_labels()) or "・通信処理"
            reply = QMessageBox.question(
                self,
                "終了の確認",
                f"処理中の操作があります。\n{labels}\n\n完了を待ってから終了しますか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self.shutdown()
        super().closeEvent(event)

    def shutdown(self) -> None:
        """実行中の処理の完了を待ち、通信資源を解放する（複数回呼んでよい）。"""
        if self._shut_down:
            return
        self._shut_down = True
        self.detail_panel.close_image_viewer()
        if self._local_api is not None and self._local_api_starting:
            # 起動待ちの間に閉じた場合は、待たずに起動中の子プロセスを止める
            self._local_api.stop()
        self._runner.wait()
        close = getattr(self._api_client, "close", None)
        if callable(close):
            close()
        if self._local_api is not None:
            # 自分が起動した子プロセスだけを停止する（手動起動のAPIは止めない）
            self._local_api.stop()
