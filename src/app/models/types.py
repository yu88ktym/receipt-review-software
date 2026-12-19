from __future__ import annotations

from typing import TypedDict


class JournalLine(TypedDict, total=False):
    side: str
    account_id: str | None
    account_name: str
    account_type: str
    amount: int
    item_name: str | None
    memo: str | None
    tax_included: bool


class JournalEntry(TypedDict, total=False):
    debit_lines: list[JournalLine]
    credit_lines: list[JournalLine]
    total_amount: int | None
    payment_method_detail: str | None
    is_tax_included: bool


class ReceiptInfo(TypedDict, total=False):
    purchased_at: str | None
    store_name: str | None
    total_amount: int | None
    payment_method: str | None
    is_finalized_parent: bool
    journal_entry: JournalEntry | None


class ImageMeta(TypedDict, total=False):
    image_id: str
    upload_id: str
    sha256: str
    original_image_url: str
    thumb_image_url: str
    duplicate_of: str | None
    dedup_hit: bool
    status: str
    quality_level: str
    integrity_status: str
    ocr_failed: bool | None
    created_at: str
    updated_at: str | None
    rev: int
    # 一覧・差分APIのみが返す厚いデータ（単体詳細 GET /api/images/{id} には含まれない）
    ocr_text: str | None
    ocr_receipt_info: ReceiptInfo | None
    final_receipt: ReceiptInfo | None
    flags: list[str] | None


class ImageListResponse(TypedDict):
    """GET /api/images の本文。"""

    items: list[ImageMeta]
    total: int
    page: int
    page_size: int
    max_updated_at: str | None


class IngestImageResponse(TypedDict):
    """POST /api/images（201）の本文。"""

    image_id: str
    status: str
    quality_level: str
    dedup_hit: bool
    sha256: str
    created_at: str


class SetDuplicateResponse(TypedDict):
    ok: bool
    image_id: str
    parent_id: str


class UnsetDuplicateResponse(TypedDict):
    ok: bool
    image_id: str


class ReverseParentResponse(TypedDict):
    ok: bool
    new_parent_id: str
    old_parent_id: str


class DustboxResponse(TypedDict):
    """POST/DELETE /api/images/{id}/dustbox（200）の本文。"""

    ok: bool
    image_id: str


class FinalizeReceiptResponse(TypedDict):
    ok: bool
    image_id: str


class ReprocessOcrResponse(TypedDict):
    ok: bool
    image_id: str
    status: str
    quality_level: str
    ocr_failed: bool | None


class ApiMetaSettings(TypedDict, total=False):
    list_default_page_size: int
    list_max_page_size: int
    gzip_min_bytes: int


class ApiMetaResponse(TypedDict, total=False):
    """GET /api/meta の本文。"""

    version: str
    use_local: bool
    settings: ApiMetaSettings
