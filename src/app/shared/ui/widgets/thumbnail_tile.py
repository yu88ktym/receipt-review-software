"""サムネイルタイルウィジェット。一覧のサムネイル表示で各レシートを表すカード。"""
from __future__ import annotations

from PySide6.QtWidgets import QFrame, QVBoxLayout, QLabel
from PySide6.QtCore import Qt, Signal, QRunnable, QObject, QThreadPool
from PySide6.QtGui import QImage, QPixmap

from app.shared.config.status_colors import get_row_color

_DEFAULT_TILE_W = 160
_DEFAULT_TILE_H = 200


# ---------------------------------------------------------------------------
# 非同期画像ローダー（QRunnable）
# ---------------------------------------------------------------------------

class _ImageLoaderSignals(QObject):
    """QRunnable が UI スレッドへ結果を通知するためのシグナルホルダー。"""

    done = Signal(QImage)


class _ImageLoader(QRunnable):
    """バックグラウンドスレッドで画像を取得・デコード・スケーリングするワーカー。"""

    def __init__(
        self,
        image_source,
        image_id: str,
        w: int,
        h: int,
    ) -> None:
        super().__init__()
        self._image_source = image_source
        self._image_id = image_id
        self._w = w
        self._h = h
        self.signals = _ImageLoaderSignals()

    def run(self) -> None:
        try:
            image_bytes = self._image_source.get_image_file(self._image_id, "thumb")
        except Exception:
            return
        if not image_bytes:
            return
        # QPixmap は GUI スレッド専用のため、ワーカーでは QImage で扱う
        image = QImage()
        image.loadFromData(image_bytes)
        if image.isNull():
            return
        scaled = image.scaled(
            self._w,
            self._h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.signals.done.emit(scaled)


class ReceiptTileWidget(QFrame):
    """単一レシートのサムネイルタイル。

    クリック時に clicked シグナルに data dict を渡す。
    ダブルクリック時は left_double_clicked / right_double_clicked シグナルを発火する。
    image_source が None の場合は画像なし表示のみ。
    """

    clicked = Signal(dict)
    left_double_clicked = Signal(dict)
    right_double_clicked = Signal(dict)

    def __init__(
        self,
        data: dict,
        image_source=None,
        tile_w: int = _DEFAULT_TILE_W,
        tile_h: int = _DEFAULT_TILE_H,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._data = data
        self._image_source = image_source
        self._tile_w = tile_w
        self._tile_h = tile_h
        self.setFixedSize(tile_w, tile_h)
        self._build_ui(tile_w, tile_h)
        self._apply_status_color()
        self._load_image()

    # ------------------------------------------------------------------
    # UI 構築
    # ------------------------------------------------------------------

    def _build_ui(self, tile_w: int, tile_h: int) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(2)

        # 親子ロールバッジ（dup_role が設定されている場合のみ表示）
        dup_role = self._data.get("dup_role")
        if dup_role == "parent":
            layout.addWidget(_make_role_badge("👑 親", "#FF8F00"))
        elif dup_role == "child":
            layout.addWidget(_make_role_badge("🔗 子", "#1565C0"))

        # 画像エリア（ロールバッジ分を考慮した高さ）
        badge_h = 16 if dup_role else 0
        img_h = max(tile_h - 56 - badge_h, 20)
        self.image_lbl = QLabel()
        self.image_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_lbl.setFixedHeight(img_h)
        self.image_lbl.setText("画像なし")
        self.image_lbl.setStyleSheet("background: #F5F5F5; border: none;")
        layout.addWidget(self.image_lbl)

        image_id = (
            self._data.get("image_id")
            or self._data.get("receipt_id")
            or "—"
        )
        id_lbl = QLabel(str(image_id))
        id_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        id_lbl.setWordWrap(True)
        id_lbl.setStyleSheet("font-size: 8pt; background: transparent;")
        layout.addWidget(id_lbl)

        upload_date = (
            self._data.get("created_at")
            or self._data.get("upload_date")
            or "—"
        )
        date_str = str(upload_date)
        # yyyy-mm-dd 形式に切り詰め
        if "T" in date_str:
            date_str = date_str[:10]
        date_lbl = QLabel(date_str)
        date_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        date_lbl.setStyleSheet("font-size: 8pt; background: transparent;")
        layout.addWidget(date_lbl)

    # ------------------------------------------------------------------
    # ステータス色
    # ------------------------------------------------------------------

    def _apply_status_color(self) -> None:
        status = str(self._data.get("status") or "")
        color = get_row_color(status)
        border = color.darker(130)
        self.setStyleSheet(
            f"ReceiptTileWidget {{"
            f"  background-color: {color.name()};"
            f"  border: 2px solid {border.name()};"
            f"  border-radius: 4px;"
            f"}}"
        )

    # ------------------------------------------------------------------
    # 画像読み込み（非同期）
    # ------------------------------------------------------------------

    def _load_image(self) -> None:
        if self._image_source is None:
            return
        image_id = (
            self._data.get("image_id")
            or self._data.get("receipt_id")
            or ""
        )
        if not image_id or image_id == "—":
            return
        w = self._tile_w - 8
        h = max(self._tile_h - 56, 20)
        loader = _ImageLoader(self._image_source, image_id, w, h)
        loader.signals.done.connect(self._on_image_loaded)
        QThreadPool.globalInstance().start(loader)

    def _on_image_loaded(self, image: QImage) -> None:
        self.image_lbl.setText("")
        self.image_lbl.setPixmap(QPixmap.fromImage(image))

    # ------------------------------------------------------------------
    # マウスイベント
    # ------------------------------------------------------------------

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._data)

    def mouseDoubleClickEvent(self, event) -> None:
        super().mouseDoubleClickEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.left_double_clicked.emit(self._data)
        elif event.button() == Qt.MouseButton.RightButton:
            self.right_double_clicked.emit(self._data)


def _make_role_badge(text: str, bg_color: str) -> QLabel:
    """親子ロールバッジ用のラベルを生成する。"""
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setStyleSheet(
        f"font-size: 7pt; font-weight: bold;"
        f" background-color: {bg_color}; color: #FFFFFF;"
        f" border-radius: 2px; padding: 0px 4px;"
    )
    lbl.setFixedHeight(14)
    return lbl
