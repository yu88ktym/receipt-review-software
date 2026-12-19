"""ApiClient と同じインターフェースを持つインメモリ実装（UI確認・テスト用）。

実APIの一覧（ページ・件数・ETag/304）、単体詳細（薄いデータ）、
各更新系の応答形を模倣する。``USE_MOCK=true`` で GUI からも利用できる。
"""
from __future__ import annotations

import copy
import functools
import hashlib
import json
import threading
import uuid
from datetime import datetime, timedelta, timezone

import requests

from app.api.listing import ListPage, ListQuery
from app.api.mocks.data import DUMMY_IMAGES, DUMMY_META, make_journal_entry
from app.api.upload_media import guess_upload_mime
from app.shared.models.types import (
    ApiMetaResponse,
    DustboxResponse,
    FinalizeReceiptResponse,
    ImageMeta,
    IngestImageResponse,
    ReprocessOcrResponse,
    ReverseParentResponse,
    SetDuplicateResponse,
    UnsetDuplicateResponse,
)

_JST = timezone(timedelta(hours=9))
_THICK_ONLY_KEYS = ("ocr_text", "ocr_receipt_info", "final_receipt")


def _parse_iso(value: str) -> datetime:
    """実APIと同じく、タイムゾーンなしの値は UTC として扱う。"""
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _http_error(status: int, code: str, message: str) -> requests.HTTPError:
    resp = requests.Response()
    resp.status_code = status
    resp._content = json.dumps({"detail": {"code": code, "message": message}}).encode("utf-8")
    resp.headers["Content-Type"] = "application/json"
    return requests.HTTPError(f"{status} {code}", response=resp)


def _locked(method):
    """GUI のワーカースレッドから同時に呼ばれても状態が壊れないようにする。"""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class MockApiClient:
    """ApiClient と同一インターフェースを持つインメモリ実装。"""

    def __init__(self, images: list[ImageMeta] | None = None) -> None:
        self._lock = threading.RLock()
        source = DUMMY_IMAGES if images is None else images
        self._images: list[ImageMeta] = [copy.deepcopy(img) for img in source]
        self._meta: ApiMetaResponse = copy.deepcopy(DUMMY_META)
        self._upload_ids: dict[str, str] = {}
        self._manual_quality: dict[str, tuple[bool, bool]] = {}
        # テストから呼び出し履歴を確認するための記録
        self.list_calls: list[tuple[ListQuery, str]] = []

    def fork(self) -> MockApiClient:
        """モック実装では状態共有のまま同一インスタンスを返す。"""
        return self

    def close(self) -> None:
        pass

    # ------------------------------------------------------------------
    # ヘルス・メタ情報
    # ------------------------------------------------------------------

    def get_health(self) -> dict:
        return {"ok": True, "service": "receipt-local-api", "mock": True}

    @_locked
    def get_meta(self) -> ApiMetaResponse:
        return copy.deepcopy(self._meta)

    # ------------------------------------------------------------------
    # 一覧取得
    # ------------------------------------------------------------------

    @_locked
    def list_images(self, query: ListQuery | None = None, etag: str = "") -> ListPage:
        query = query or ListQuery()
        self.list_calls.append((query, etag))
        items = self._filtered(query)
        start = (query.page - 1) * query.page_size
        page_items = items[start:start + query.page_size]
        updated = [i["updated_at"] for i in page_items if i.get("updated_at")]
        body = {
            "items": page_items,
            "total": len(items),
            "page": query.page,
            "page_size": query.page_size,
            "max_updated_at": max(updated, key=_parse_iso) if updated else None,
        }
        body_json = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        new_etag = hashlib.sha256(body_json.encode("utf-8")).hexdigest()
        if etag and etag == new_etag:
            return ListPage(page=query.page, page_size=query.page_size, etag=etag, not_modified=True)
        return ListPage(
            items=copy.deepcopy(page_items),
            total=body["total"],
            page=query.page,
            page_size=query.page_size,
            max_updated_at=body["max_updated_at"],
            etag=new_etag,
        )

    def _filtered(self, query: ListQuery) -> list[ImageMeta]:
        items = list(self._images)
        if query.q:
            items = [i for i in items if query.q in (i.get("ocr_text") or "")]
        if query.status:
            items = [i for i in items if i.get("status") == query.status]
        if query.quality_level:
            items = [i for i in items if i.get("quality_level") == query.quality_level]
        if query.exclude_dup:
            items = [i for i in items if not i.get("duplicate_of")]
        if query.since:
            since = _parse_iso(query.since)
            items = [i for i in items if i.get("created_at") and _parse_iso(i["created_at"]) >= since]
        if query.until:
            until = _parse_iso(query.until)
            items = [i for i in items if i.get("created_at") and _parse_iso(i["created_at"]) <= until]
        epoch = datetime.min.replace(tzinfo=timezone.utc)
        items.sort(
            key=lambda i: _parse_iso(i["created_at"]) if i.get("created_at") else epoch,
            reverse=query.sort == "desc",
        )
        return items

    # ------------------------------------------------------------------
    # 単一画像
    # ------------------------------------------------------------------

    @_locked
    def get_image(self, image_id: str) -> ImageMeta:
        """単体詳細。実APIと同じく OCR結果・確定値を含まない薄いデータを返す。"""
        img = self._find(image_id)
        return copy.deepcopy({k: v for k, v in img.items() if k not in _THICK_ONLY_KEYS})

    @_locked
    def get_image_file(self, image_id: str, variant: str = "thumb") -> bytes:
        self._find(image_id)
        return b""

    # ------------------------------------------------------------------
    # 登録・更新
    # ------------------------------------------------------------------

    @_locked
    def ingest_image(
        self, image_bytes: bytes, upload_id: str, filename: str = "upload.jpg"
    ) -> IngestImageResponse:
        guess_upload_mime(filename)
        if not image_bytes:
            raise _http_error(400, "bad_request", "empty file")
        if upload_id in self._upload_ids:
            return self._ingest_response(self._find(self._upload_ids[upload_id]))
        sha256 = hashlib.sha256(image_bytes).hexdigest()
        dedup_hit = any(i.get("sha256") == sha256 for i in self._images)
        now = self._now()
        new_id = f"R-{uuid.uuid4().hex[:6].upper()}"
        img: ImageMeta = {
            "image_id": new_id,
            "upload_id": upload_id,
            "sha256": sha256,
            "original_image_url": f"mock/{new_id}/original.jpg",
            "thumb_image_url": f"mock/{new_id}/thumb.jpg",
            "duplicate_of": None,
            "dedup_hit": dedup_hit,
            "status": "INGESTED",
            "quality_level": "UNKNOWN",
            "integrity_status": "NO_APPROACH",
            "ocr_text": None,
            "ocr_receipt_info": None,
            "final_receipt": None,
            "ocr_failed": None,
            "created_at": now,
            "updated_at": now,
            "rev": 1,
        }
        self._images.append(img)
        self._upload_ids[upload_id] = new_id
        return self._ingest_response(img)

    @staticmethod
    def _ingest_response(img: ImageMeta) -> IngestImageResponse:
        return {
            "image_id": img["image_id"],
            "status": img.get("status", "INGESTED"),
            "quality_level": img.get("quality_level", "UNKNOWN"),
            "dedup_hit": bool(img.get("dedup_hit")),
            "sha256": img.get("sha256", ""),
            "created_at": img.get("created_at", ""),
        }

    @_locked
    def move_to_dustbox(self, image_id: str) -> DustboxResponse:
        self._touch(self._find(image_id), status="DROPPED")
        return {"ok": True, "image_id": image_id}

    @_locked
    def restore_from_dustbox(self, image_id: str) -> DustboxResponse:
        self._touch(self._find(image_id), status="INGESTED")
        return {"ok": True, "image_id": image_id}

    @_locked
    def finalize_receipt(self, image_id: str, body: dict) -> FinalizeReceiptResponse:
        img = self._find(image_id)
        img["final_receipt"] = _normalize_receipt_info(body)
        self._touch(img, status="FINAL_UPDATED")
        return {"ok": True, "image_id": image_id}

    @_locked
    def revise_final_receipt(self, image_id: str, body: dict) -> FinalizeReceiptResponse:
        return self.finalize_receipt(image_id, body)

    @_locked
    def reprocess_ocr(self, image_id: str) -> ReprocessOcrResponse:
        img = self._find(image_id)
        if img.get("status") == "DROPPED":
            raise _http_error(422, "ror.already_dropped", "ゴミ箱の画像は再OCRできません。")
        current_ocr = img.get("ocr_receipt_info") or {}
        img["ocr_receipt_info"] = _normalize_receipt_info(current_ocr)
        img["quality_level"] = "NO_PROBLEM"
        img["ocr_failed"] = False
        self._touch(img, status="OCR_DONE")
        return {
            "ok": True,
            "image_id": image_id,
            "status": "OCR_DONE",
            "quality_level": "NO_PROBLEM",
            "ocr_failed": False,
        }

    @_locked
    def set_duplicate(self, image_id: str, parent_id: str) -> SetDuplicateResponse:
        self._find(parent_id)
        img = self._find(image_id)
        img["duplicate_of"] = parent_id
        self._touch(img)
        return {"ok": True, "image_id": image_id, "parent_id": parent_id}

    @_locked
    def unset_duplicate(self, image_id: str, parent_id: str) -> UnsetDuplicateResponse:
        img = self._find(image_id)
        img["duplicate_of"] = None
        self._touch(img)
        return {"ok": True, "image_id": image_id}

    @_locked
    def reverse_parent(self, old_parent_id: str, new_parent_id: str) -> ReverseParentResponse:
        old_parent = self._find(old_parent_id)
        new_parent = self._find(new_parent_id)
        for img in self._images:
            if img.get("duplicate_of") == old_parent_id and img is not new_parent:
                img["duplicate_of"] = new_parent_id
                self._touch(img)
        new_parent["duplicate_of"] = None
        old_parent["duplicate_of"] = new_parent_id
        self._touch(new_parent)
        self._touch(old_parent)
        return {"ok": True, "new_parent_id": new_parent_id, "old_parent_id": old_parent_id}

    @_locked
    def update_manual_quality(self, image_id: str, is_receipt: bool, is_text_legible: bool) -> None:
        """実APIの 204 と同じく戻り値なし。

        実APIと同じく、各フラグは True のとき「問題あり」を表す（いずれか True → LOW）。
        """
        img = self._find(image_id)
        if img.get("status") in ("FINAL_UPDATED", "FINAL_UPDATED_CHILD"):
            raise _http_error(400, "umq.already_finalized", "対象の Image は確定済みのため、品質情報を更新できません。")
        flags = (bool(is_receipt), bool(is_text_legible))
        if self._manual_quality.get(image_id) == flags:
            raise _http_error(
                400, "umq.invalid_update",
                "is_receipt と is_text_legible のいずれも現在の値と同じため、更新は不要です。",
            )
        self._manual_quality[image_id] = flags
        img["quality_level"] = "LOW" if any(flags) else "NO_PROBLEM"
        self._touch(img)

    # ------------------------------------------------------------------
    # 内部ヘルパー
    # ------------------------------------------------------------------

    def _find(self, image_id: str) -> ImageMeta:
        for img in self._images:
            if img["image_id"] == image_id:
                return img
        raise _http_error(404, "not_found", "image not found")

    @staticmethod
    def _now() -> str:
        return datetime.now(_JST).isoformat()

    def _touch(self, img: ImageMeta, *, status: str | None = None) -> None:
        if status is not None:
            img["status"] = status
        img["updated_at"] = self._now()
        img["rev"] = int(img.get("rev") or 0) + 1


def _normalize_receipt_info(body: dict) -> dict:
    receipt = dict(body)
    receipt.setdefault("is_finalized_parent", False)
    if "journal_entry" not in receipt or receipt["journal_entry"] is None:
        receipt["journal_entry"] = make_journal_entry(
            receipt.get("total_amount"),
            receipt.get("payment_method"),
        )
    return receipt
