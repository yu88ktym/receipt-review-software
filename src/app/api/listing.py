"""一覧API（GET /api/images）の検索条件と取得結果。"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from app.shared.models.types import ImageMeta

API_MAX_PAGE_SIZE = 100
API_DEFAULT_PAGE_SIZE = 20


@dataclass(frozen=True)
class ListQuery:
    """一覧APIへ渡すクエリ。frozen なので検索条件・ページごとのキャッシュキーに使える。

    - ``q``: OCR テキストの部分一致（大文字小文字を区別）。画像IDや店名は対象外。
    - ``since`` / ``until``: ``created_at`` と比較する ISO 8601 日時。
    - ``sort``: ``created_at`` の昇順 ``asc`` / 降順 ``desc``。
    """

    page: int = 1
    page_size: int = API_DEFAULT_PAGE_SIZE
    q: str | None = None
    status: str | None = None
    quality_level: str | None = None
    exclude_dup: bool = False
    since: str | None = None
    until: str | None = None
    sort: str = "desc"

    def __post_init__(self) -> None:
        if self.page < 1:
            raise ValueError(f"page は 1 以上: {self.page}")
        if not 1 <= self.page_size <= API_MAX_PAGE_SIZE:
            raise ValueError(f"page_size は 1〜{API_MAX_PAGE_SIZE}: {self.page_size}")
        if self.sort not in ("asc", "desc"):
            raise ValueError(f"sort は asc / desc: {self.sort!r}")

    def with_page(self, page: int) -> ListQuery:
        return replace(self, page=page)

    def to_params(self) -> dict[str, str]:
        params: dict[str, str] = {
            "page": str(self.page),
            "page_size": str(self.page_size),
            "sort": self.sort,
        }
        if self.q:
            params["q"] = self.q
        if self.status:
            params["status"] = self.status
        if self.quality_level:
            params["quality_level"] = self.quality_level
        if self.exclude_dup:
            params["exclude_dup"] = "true"
        if self.since:
            params["since"] = self.since
        if self.until:
            params["until"] = self.until
        return params


@dataclass(frozen=True)
class ListPage:
    """一覧APIの1ページ分の結果。

    ``not_modified`` が True の場合はサーバが 304 を返したことを表し、
    ``items`` / ``total`` は意味を持たない（呼び出し側が前回の結果を再利用する）。
    200 の空一覧は ``not_modified=False`` かつ ``items=[]`` で表す。
    """

    items: list[ImageMeta] = field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = API_DEFAULT_PAGE_SIZE
    max_updated_at: str | None = None
    etag: str = ""
    not_modified: bool = False
