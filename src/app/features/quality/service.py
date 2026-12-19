"""品質確認の一覧取得と手動品質の更新。PySide6 に依存しない。

手動品質 API（``PATCH /api/images/{id}/manual-quality``）の ``is_receipt`` / ``is_text_legible`` は
互換性のため名前と意味が逆で、**True のとき「問題あり」**（レシートとして認識できない／文字が判読
できない）を表す。いずれかが True なら品質は LOW、両方 False なら NO_PROBLEM になる。
画面ではこの取り違えを避けるため ``not_receipt`` / ``illegible`` という名前で扱う。
"""
from __future__ import annotations

from typing import Protocol

from app.features.receipts.service import ReceiptFilters, ReceiptPage, ReceiptsService

QUALITY_LEVELS = ("OCR_LOW", "LOW", "NO_PROBLEM", "UNKNOWN")
DEFAULT_QUALITY_FILTER = "OCR_LOW"

# 確定済みの画像は API が品質更新を拒否する（400 umq.already_finalized）
_LOCKED_STATUSES = frozenset({"FINAL_UPDATED", "FINAL_UPDATED_CHILD"})


class ManualQualityClient(Protocol):
    def update_manual_quality(self, image_id: str, is_receipt: bool, is_text_legible: bool) -> None: ...


def can_update_quality(status: str | None) -> bool:
    return (status or "") not in _LOCKED_STATUSES


class QualityService:
    def __init__(self, receipts: ReceiptsService, client: ManualQualityClient) -> None:
        self._receipts = receipts
        self._client = client

    def fetch_page(
        self,
        quality_level: str | None,
        *,
        page: int = 1,
        page_size: int | None = None,
        force_refresh: bool = False,
    ) -> ReceiptPage:
        """品質レベルで絞り込んだ一覧を API 側のページングで取得する。None はすべて。"""
        filters = ReceiptFilters(quality_level=quality_level or None)
        return self._receipts.fetch_page(filters, page=page, page_size=page_size, force_refresh=force_refresh)

    def update(self, image_id: str, *, not_receipt: bool, illegible: bool) -> None:
        """手動品質を送る（成功は 204）。呼び出し側は成功後に一覧を再取得する。"""
        self._client.update_manual_quality(image_id, is_receipt=not_receipt, is_text_legible=illegible)
