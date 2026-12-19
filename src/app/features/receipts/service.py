from __future__ import annotations

import math
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Protocol

import requests

from app.api.listing import API_MAX_PAGE_SIZE, ListPage, ListQuery
from app.shared.models.types import DustboxResponse, ImageMeta, ReprocessOcrResponse

# receipt_api は created_at を Asia/Tokyo で保存し、タイムゾーンなしの値を UTC と解釈する。
# 日付だけの絞り込みは日本時間の 00:00:00〜23:59:59.999999 に変換して送る。
LIST_DATE_TZ = timezone(timedelta(hours=9), "Asia/Tokyo")
DEFAULT_PAGE_SIZE = 50


class ListClient(Protocol):
    def list_images(self, query: ListQuery | None = None, etag: str = "") -> ListPage: ...

    def get_image(self, image_id: str) -> ImageMeta: ...


class ReceiptsClient(ListClient, Protocol):
    def get_image_file(self, image_id: str, variant: str = "thumb") -> bytes: ...

    def move_to_dustbox(self, image_id: str) -> DustboxResponse: ...

    def restore_from_dustbox(self, image_id: str) -> DustboxResponse: ...

    def reprocess_ocr(self, image_id: str) -> ReprocessOcrResponse: ...


def to_api_datetime(value: str | None, *, end_of_day: bool = False) -> str | None:
    """``yyyy-MM-dd`` を日本時間の日の始まり／終わりの ISO 8601 へ変換する。

    すでに時刻を含む値はそのまま返す。
    """
    if not value:
        return None
    text = str(value).strip()
    if len(text) != 10:
        return text
    day = date.fromisoformat(text)
    clock = time.max if end_of_day else time.min
    return datetime.combine(day, clock, tzinfo=LIST_DATE_TZ).isoformat()


@dataclass(frozen=True)
class ReceiptFilters:
    """画面の検索条件。一覧APIのクエリへ変換して使う。

    ``keyword`` は API の ``q``（OCR テキストの部分一致・大文字小文字を区別）へ渡す。
    """

    keyword: str | None = None
    status: str | None = None
    quality_level: str | None = None
    exclude_duplicates: bool = False
    since: str | None = None
    until: str | None = None
    sort: str = "desc"

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any] | None) -> ReceiptFilters:
        values = values or {}
        return cls(
            keyword=(values.get("keyword") or None),
            status=values.get("status") or None,
            quality_level=values.get("quality_level") or None,
            exclude_duplicates=bool(values.get("exclude_duplicates")),
            since=values.get("since") or None,
            until=values.get("until") or None,
            sort=values.get("sort") or "desc",
        )

    def to_query(self, *, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> ListQuery:
        return ListQuery(
            page=page,
            page_size=min(max(1, page_size), API_MAX_PAGE_SIZE),
            q=self.keyword,
            status=self.status,
            quality_level=self.quality_level,
            exclude_dup=self.exclude_duplicates,
            since=to_api_datetime(self.since),
            until=to_api_datetime(self.until, end_of_day=True),
            sort=self.sort,
        )


@dataclass(frozen=True)
class ReceiptPage:
    """画面へ渡す1ページ分の一覧と総件数。"""

    items: list[ImageMeta]
    total: int
    page: int
    page_size: int

    @property
    def num_pages(self) -> int:
        return max(1, math.ceil(self.total / self.page_size)) if self.page_size else 1


class ReceiptsService:
    """レシート一覧の取得・キャッシュ・詳細再取得を担うサービス層。

    - 一覧は API 側でページング・絞り込みを行い、``total`` を画面のページングに使う。
    - キャッシュと ETag は検索条件・ページ（:class:`ListQuery`）ごとに保持する。
      304 は前回の結果を再利用し、200 の空一覧はキャッシュを空にする。
    - 通信失敗は例外として呼び出し側へ伝え、空の一覧として扱わない。
    """

    def __init__(self, client: ReceiptsClient, *, default_page_size: int = DEFAULT_PAGE_SIZE) -> None:
        self._client = client
        self._default_page_size = default_page_size
        self._pages: dict[ListQuery, ListPage] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # 一覧
    # ------------------------------------------------------------------

    def fetch_page(
        self,
        filters: ReceiptFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
        force_refresh: bool = False,
    ) -> ReceiptPage:
        """1ページ分を返す。force_refresh 時は ETag 付きで再検証する。"""
        query = _as_filters(filters).to_query(page=page, page_size=page_size or self._default_page_size)
        result = self._load(query, revalidate=force_refresh)
        return ReceiptPage(
            items=list(result.items),
            total=result.total,
            page=query.page,
            page_size=query.page_size,
        )

    def fetch_all(
        self,
        filters: ReceiptFilters | Mapping[str, Any] | None = None,
        *,
        force_refresh: bool = True,
    ) -> list[ImageMeta]:
        """条件に一致する全件を、API の最大ページサイズで全ページ取得して返す。"""
        base = _as_filters(filters).to_query(page=1, page_size=API_MAX_PAGE_SIZE)
        collected: list[ImageMeta] = []
        seen: set[str] = set()
        page = 1
        while True:
            result = self._load(base.with_page(page), revalidate=force_refresh)
            for item in result.items:
                image_id = str(item.get("image_id") or "")
                if image_id in seen:
                    continue
                seen.add(image_id)
                collected.append(item)
            if not result.items or page * base.page_size >= result.total:
                return collected
            page += 1

    def fetch_list(
        self,
        *,
        status: str | None = None,
        quality_level: str | None = None,
        keyword: str | None = None,
        since: str | None = None,
        until: str | None = None,
        exclude_duplicates: bool = False,
        sort: str = "desc",
        force_refresh: bool = False,
    ) -> list[ImageMeta]:
        """条件に一致する全件を返す（旧インターフェース互換）。"""
        filters = ReceiptFilters(
            keyword=keyword,
            status=status,
            quality_level=quality_level,
            exclude_duplicates=exclude_duplicates,
            since=since,
            until=until,
            sort=sort,
        )
        return self.fetch_all(filters, force_refresh=force_refresh)

    def invalidate_cache(self) -> None:
        """キャッシュと ETag をすべて破棄する（次回は条件なしで取得する）。"""
        with self._lock:
            self._pages.clear()

    # ------------------------------------------------------------------
    # 詳細
    # ------------------------------------------------------------------

    def get_receipt(self, image_id: str, *, force_refresh: bool = False) -> ImageMeta | None:
        """OCR結果・確定値を含む1件を返す。存在しなければ None。

        単体詳細 ``GET /api/images/{id}`` は OCR結果・確定値を含まないため、
        再取得時は単体詳細で ``created_at`` を確認し、その時刻で絞った一覧から厚いデータを取る。
        通信失敗は例外として送出する。
        """
        if not force_refresh:
            cached = self._find_cached(image_id)
            if cached is not None:
                return cached
        try:
            thin = self._client.get_image(image_id)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return None
            raise
        created_at = thin.get("created_at")
        if created_at:
            query = ListQuery(page_size=API_MAX_PAGE_SIZE, since=created_at, until=created_at)
            while True:
                result = self._client.list_images(query)
                for item in result.items:
                    if item.get("image_id") == image_id:
                        return item
                if not result.items or query.page * query.page_size >= result.total:
                    break
                query = query.with_page(query.page + 1)
        return thin

    # ------------------------------------------------------------------
    # 画像・ゴミ箱・再OCR
    # ------------------------------------------------------------------

    def get_image_file(self, image_id: str, variant: str = "thumb") -> bytes:
        """サムネイル（thumb）または原本（original）の画像バイナリを返す。"""
        return self._client.get_image_file(image_id, variant)

    def move_to_dustbox(self, image_id: str) -> DustboxResponse:
        return self._client.move_to_dustbox(image_id)

    def restore_from_dustbox(self, image_id: str) -> DustboxResponse:
        return self._client.restore_from_dustbox(image_id)

    def reprocess_ocr(self, image_id: str) -> ReprocessOcrResponse:
        return self._client.reprocess_ocr(image_id)

    # ------------------------------------------------------------------
    # 内部ヘルパー
    # ------------------------------------------------------------------

    def _load(self, query: ListQuery, *, revalidate: bool) -> ListPage:
        # 通信中はロックを保持しない（複数タブの取得を並行させる）
        with self._lock:
            cached = self._pages.get(query)
        if cached is not None and not revalidate:
            return cached
        result = self._client.list_images(query, etag=cached.etag if cached else "")
        if result.not_modified:
            if cached is not None:
                return cached
            # キャッシュが無いのに 304 が返った場合は条件なしで取り直す
            result = self._client.list_images(query)
            if result.not_modified:
                raise RuntimeError("一覧APIが条件なしの要求に 304 を返しました。")
        with self._lock:
            self._pages[query] = result
        return result

    def _find_cached(self, image_id: str) -> ImageMeta | None:
        with self._lock:
            for page in self._pages.values():
                for item in page.items:
                    if item.get("image_id") == image_id:
                        return item
        return None


def _as_filters(filters: ReceiptFilters | Mapping[str, Any] | None) -> ReceiptFilters:
    if isinstance(filters, ReceiptFilters):
        return filters
    return ReceiptFilters.from_mapping(filters)
