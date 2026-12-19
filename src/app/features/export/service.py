"""CSV エクスポート。PySide6 に依存しない。

出力対象は「確定済み（FINAL_UPDATED）・重複の子を除く・全件」。値は一覧APIの厚いデータの
``final_receipt`` から取る（単体詳細 ``GET /api/images/{id}`` には確定値が含まれないため使わない）。
"""
from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from app.features.receipts.service import ReceiptFilters
from app.shared.models.types import ImageMeta

EXPORT_STATUS = "FINAL_UPDATED"

# Streamlit 版の列名を引き継ぐ（一覧APIに flags がないため flags 列は出力しない）
CSV_HEADERS = (
    "receipt_id",
    "upload_at",
    "purchase_date",
    "total_amount",
    "store_name",
    "payment_method",
    "status",
)

EXPORT_FILTERS = ReceiptFilters(status=EXPORT_STATUS, exclude_duplicates=True, sort="asc")


class AllPagesSource(Protocol):
    def fetch_all(self, filters: ReceiptFilters | None = None, *, force_refresh: bool = True) -> list[ImageMeta]: ...


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def row_from_item(item: Mapping[str, Any]) -> dict[str, str]:
    final = item.get("final_receipt") or {}
    return {
        "receipt_id": _text(item.get("image_id")),
        "upload_at": _text(item.get("created_at")),
        "purchase_date": _text(final.get("purchased_at")),
        "total_amount": _text(final.get("total_amount")),
        "store_name": _text(final.get("store_name")),
        "payment_method": _text(final.get("payment_method")),
        "status": _text(item.get("status")),
    }


def build_rows(items: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    """確定済み・重複でない項目だけを、アップロード日時の古い順に行へ変換する。"""
    rows = [
        row_from_item(item)
        for item in items
        if item.get("status") == EXPORT_STATUS and not item.get("duplicate_of")
    ]
    rows.sort(key=lambda r: (r["upload_at"], r["receipt_id"]))
    return rows


def to_csv_bytes(rows: Iterable[Mapping[str, str]]) -> bytes:
    """BOM 付き UTF-8・CRLF 改行の CSV。カンマ・改行・引用符を含む値は引用符で囲む。"""
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=CSV_HEADERS, extrasaction="ignore", lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


class ExportService:
    def __init__(self, source: AllPagesSource) -> None:
        self._source = source

    def collect_rows(self) -> list[dict[str, str]]:
        """一覧APIを全ページ取得して出力行を作る。通信失敗は例外として伝える。"""
        items = self._source.fetch_all(EXPORT_FILTERS, force_refresh=True)
        return build_rows(items)
