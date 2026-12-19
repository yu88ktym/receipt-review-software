from __future__ import annotations

import threading
from typing import Any

import requests

from app.api.errors import ApiConnectionError
from app.api.listing import ListPage, ListQuery
from app.api.routes import ApiRoutes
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

# (接続, 読み取り) 秒。取り込み・再OCRはクラウド側でOCRが走るため読み取りを長めに取る。
DEFAULT_TIMEOUT: tuple[float, float] = (5.0, 30.0)
LONG_TIMEOUT: tuple[float, float] = (5.0, 180.0)


class _ImageCache:
    """画像バイナリのスレッドセーフなキャッシュ。fork したクライアント間で共有する。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[tuple[str, str], bytes] = {}

    def get(self, key: tuple[str, str]) -> bytes | None:
        with self._lock:
            return self._data.get(key)

    def put(self, key: tuple[str, str], value: bytes) -> None:
        with self._lock:
            self._data[key] = value


class ApiClient:
    """ローカルAPIとのHTTP通信を担うクライアント。

    GUI はクラウドのAPIキーを持たない。クラウドURL・キーはローカルAPI側の設定。
    ``requests.Session`` はスレッドセーフではないため、スレッドごとに別のセッションを使う。
    同じインスタンスをワーカースレッドから呼び出してよい。
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: tuple[float, float] = DEFAULT_TIMEOUT,
        long_timeout: tuple[float, float] = LONG_TIMEOUT,
        _image_cache: _ImageCache | None = None,
    ) -> None:
        self._base_url = base_url
        self._timeout = timeout
        self._long_timeout = long_timeout
        self._routes = ApiRoutes(base_url)
        self._local = threading.local()
        self._sessions: list[requests.Session] = []
        self._sessions_lock = threading.Lock()
        self._image_cache = _image_cache or _ImageCache()

    @property
    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            # ローカルAPI（127.0.0.1）への通信を HTTP_PROXY 等のプロキシへ流さない
            session.trust_env = False
            self._local.session = session
            with self._sessions_lock:
                self._sessions.append(session)
        return session

    @property
    def base_url(self) -> str:
        return self._base_url

    def fork(self) -> ApiClient:
        """独立したセッションを持つクライアントを返す（画像キャッシュは共有）。"""
        return type(self)(
            self._base_url,
            timeout=self._timeout,
            long_timeout=self._long_timeout,
            _image_cache=self._image_cache,
        )

    def close(self) -> None:
        with self._sessions_lock:
            sessions, self._sessions = self._sessions, []
        self._local = threading.local()
        for session in sessions:
            session.close()

    # ------------------------------------------------------------------
    # 共通
    # ------------------------------------------------------------------

    def _request(
        self,
        method: str,
        url: str,
        *,
        timeout: tuple[float, float] | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        try:
            return self._session.request(method, url, timeout=timeout or self._timeout, **kwargs)
        except requests.Timeout as exc:
            raise ApiConnectionError(f"ローカルAPIの応答がタイムアウトしました: {method} {url}", url=url) from exc
        except requests.ConnectionError as exc:
            raise ApiConnectionError(f"ローカルAPIへ接続できません: {method} {url}", url=url) from exc

    @staticmethod
    def _json(resp: requests.Response) -> Any:
        resp.raise_for_status()
        return resp.json()

    # ------------------------------------------------------------------
    # ヘルス・メタ情報
    # ------------------------------------------------------------------

    def get_health(self) -> dict:
        """ローカルAPI自身の ``GET /health``。"""
        return self._json(self._request("GET", self._routes.health()))

    def get_meta(self) -> ApiMetaResponse:
        return self._json(self._request("GET", self._routes.meta()))

    # ------------------------------------------------------------------
    # 一覧取得
    # ------------------------------------------------------------------

    def list_images(self, query: ListQuery | None = None, etag: str = "") -> ListPage:
        """一覧を1ページ取得する。

        ``etag`` を渡すと ``If-None-Match`` を付け、304 の場合は
        ``ListPage(not_modified=True, etag=etag)`` を返す（本文は読まない）。
        """
        query = query or ListQuery()
        headers = {"If-None-Match": etag} if etag else {}
        resp = self._request("GET", self._routes.images(), params=query.to_params(), headers=headers)
        if resp.status_code == 304:
            return ListPage(page=query.page, page_size=query.page_size, etag=etag, not_modified=True)
        data = self._json(resp)
        return ListPage(
            items=list(data.get("items") or []),
            total=int(data.get("total") or 0),
            page=int(data.get("page") or query.page),
            page_size=int(data.get("page_size") or query.page_size),
            max_updated_at=data.get("max_updated_at"),
            etag=resp.headers.get("ETag", ""),
        )

    # ------------------------------------------------------------------
    # 単一画像
    # ------------------------------------------------------------------

    def get_image(self, image_id: str) -> ImageMeta:
        """単体詳細（薄いデータ。OCR結果・確定値を含まない）。"""
        return self._json(self._request("GET", self._routes.image(image_id)))

    def get_image_file(self, image_id: str, variant: str = "thumb") -> bytes:
        """画像バイナリを取得する。variant は "original" / "thumb"。

        同一 (image_id, variant) の結果はインメモリキャッシュから返す。
        """
        key = (image_id, variant)
        cached = self._image_cache.get(key)
        if cached is not None:
            return cached
        resp = self._request("GET", self._routes.image_file(image_id), params={"variant": variant})
        resp.raise_for_status()
        data = resp.content
        self._image_cache.put(key, data)
        return data

    # ------------------------------------------------------------------
    # 登録・更新
    # ------------------------------------------------------------------

    def ingest_image(
        self, image_bytes: bytes, upload_id: str, filename: str = "upload.jpg"
    ) -> IngestImageResponse:
        mime = guess_upload_mime(filename)
        resp = self._request(
            "POST",
            self._routes.ingest(),
            files={"image": (filename, image_bytes, mime)},
            headers={"X-Upload-Id": upload_id},
            timeout=self._long_timeout,
        )
        return self._json(resp)

    def move_to_dustbox(self, image_id: str) -> DustboxResponse:
        return self._json(self._request("POST", self._routes.dustbox(image_id)))

    def restore_from_dustbox(self, image_id: str) -> DustboxResponse:
        return self._json(self._request("DELETE", self._routes.dustbox(image_id)))

    def finalize_receipt(self, image_id: str, body: dict) -> FinalizeReceiptResponse:
        return self._json(self._request("POST", self._routes.finalize(image_id), json=body))

    def revise_final_receipt(self, image_id: str, body: dict) -> FinalizeReceiptResponse:
        return self._json(self._request("PUT", self._routes.finalize(image_id), json=body))

    def reprocess_ocr(self, image_id: str) -> ReprocessOcrResponse:
        return self._json(
            self._request("POST", self._routes.ocr_reprocess(image_id), timeout=self._long_timeout)
        )

    def set_duplicate(self, image_id: str, parent_id: str) -> SetDuplicateResponse:
        return self._json(
            self._request("POST", self._routes.duplicate(image_id), json={"parent_id": parent_id})
        )

    def unset_duplicate(self, image_id: str, parent_id: str) -> UnsetDuplicateResponse:
        return self._json(
            self._request("DELETE", self._routes.duplicate(image_id), json={"parent_id": parent_id})
        )

    def reverse_parent(self, old_parent_id: str, new_parent_id: str) -> ReverseParentResponse:
        return self._json(
            self._request(
                "POST",
                self._routes.reverse_parent(),
                json={"old_parent_id": old_parent_id, "new_parent_id": new_parent_id},
            )
        )

    def update_manual_quality(self, image_id: str, is_receipt: bool, is_text_legible: bool) -> None:
        """手動品質を更新する。成功時は 204（本文なし）なので JSON は読まない。"""
        resp = self._request(
            "PATCH",
            self._routes.manual_quality(image_id),
            json={"is_receipt": is_receipt, "is_text_legible": is_text_legible},
        )
        resp.raise_for_status()
