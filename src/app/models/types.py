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
    # OCR結果・確定情報（ネスト構造）
    ocr_receipt_info: ReceiptInfo | None
    final_receipt: ReceiptInfo | None
    flags: list[str] | None


class IngestImageResponse(TypedDict):
    image_id: str
    upload_id: str


class SetDuplicateResponse(TypedDict):
    image_id: str
    parent_image_id: str


class UnsetDuplicateResponse(TypedDict):
    image_id: str
    parent_image_id: str


class ReverseParentResponse(TypedDict):
    old_parent_id: str
    new_parent_id: str


class FinalizeReceiptResponse(TypedDict):
    ok: bool
    image_id: str


class ReprocessOcrResponse(TypedDict):
    ok: bool
    image_id: str
    status: str
    quality_level: str
    ocr_failed: bool | None


class ApiMetaResponse(TypedDict):
    version: str
    env: str
