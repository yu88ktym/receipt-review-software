import json

import pytest
import requests

from app.api.client import DEFAULT_TIMEOUT, LONG_TIMEOUT, ApiClient
from app.api.errors import ApiConnectionError, UnsupportedUploadTypeError
from app.api.listing import ListQuery
from app.api.routes import ApiRoutes
from tests.conftest import TEST_API_BASE

_ROUTES = ApiRoutes(TEST_API_BASE)


# -----------------------------------------------------------------------
# ルート（receipt_api の現行実装と一致すること）
# -----------------------------------------------------------------------

@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (_ROUTES.health(), "/health"),
        (_ROUTES.meta(), "/api/meta"),
        (_ROUTES.images(), "/api/images"),
        (_ROUTES.image("R-1"), "/api/images/R-1"),
        (_ROUTES.image_file("R-1"), "/api/images/R-1/file"),
        (_ROUTES.ingest(), "/api/images"),
        (_ROUTES.dustbox("R-1"), "/api/images/R-1/dustbox"),
        (_ROUTES.finalize("R-1"), "/api/images/R-1/finalize"),
        (_ROUTES.ocr_reprocess("R-1"), "/api/images/R-1/ocr:reprocess"),
        (_ROUTES.duplicate("R-1"), "/api/images/R-1/duplicate"),
        (_ROUTES.reverse_parent(), "/api/images/reverse-parent"),
        (_ROUTES.manual_quality("R-1"), "/api/images/R-1/manual-quality"),
    ],
)
def test_routes_match_receipt_api(url: str, expected: str) -> None:
    assert url == TEST_API_BASE + expected


def test_client_does_not_send_api_key(api_client: ApiClient, requests_mock) -> None:
    """GUI はクラウドのAPIキーを持たない。"""
    requests_mock.get(_ROUTES.meta(), json={"version": "0.1.0"})
    api_client.get_meta()
    assert "X-API-Key" not in requests_mock.last_request.headers


# -----------------------------------------------------------------------
# get_meta / health
# -----------------------------------------------------------------------

def test_get_meta_success(api_client: ApiClient, requests_mock) -> None:
    requests_mock.get(
        _ROUTES.meta(),
        json={"version": "0.1.0", "use_local": False, "settings": {"list_max_page_size": 100}},
    )
    result = api_client.get_meta()
    assert result["version"] == "0.1.0"
    assert result["settings"]["list_max_page_size"] == 100


def test_get_meta_server_error(api_client: ApiClient, requests_mock) -> None:
    requests_mock.get(_ROUTES.meta(), status_code=500)
    with pytest.raises(requests.HTTPError):
        api_client.get_meta()


def test_get_health(api_client: ApiClient, requests_mock) -> None:
    requests_mock.get(_ROUTES.health(), json={"ok": True, "service": "receipt-local-api"})
    assert api_client.get_health()["service"] == "receipt-local-api"


# -----------------------------------------------------------------------
# list_images（ページング・絞り込み・ETag）
# -----------------------------------------------------------------------

def _list_body(items: list[dict], total: int | None = None, page: int = 1, page_size: int = 20) -> dict:
    return {
        "items": items,
        "total": len(items) if total is None else total,
        "page": page,
        "page_size": page_size,
        "max_updated_at": None,
    }


def test_list_images_sends_all_query_params(api_client: ApiClient, requests_mock) -> None:
    adapter = requests_mock.get(_ROUTES.images(), json=_list_body([], total=0, page=2, page_size=50))
    query = ListQuery(
        page=2,
        page_size=50,
        q="合計",
        status="OCR_DONE",
        quality_level="LOW",
        exclude_dup=True,
        since="2024-01-16T00:00:00+09:00",
        until="2024-01-17T23:59:59.999999+09:00",
        sort="asc",
    )
    api_client.list_images(query)
    qs = adapter.last_request.qs
    assert qs["page"] == ["2"]
    assert qs["page_size"] == ["50"]
    assert qs["q"] == ["合計"]
    assert qs["status"] == ["ocr_done"]  # requests_mock は qs を小文字化する
    assert qs["quality_level"] == ["low"]
    assert qs["exclude_dup"] == ["true"]
    assert qs["sort"] == ["asc"]
    # "+" が空白に化けないよう %2B でエンコードされること
    assert "since=2024-01-16T00%3A00%3A00%2B09%3A00" in adapter.last_request.url


def test_list_images_omits_unset_filters(api_client: ApiClient, requests_mock) -> None:
    adapter = requests_mock.get(_ROUTES.images(), json=_list_body([]))
    api_client.list_images()
    assert set(adapter.last_request.qs) == {"page", "page_size", "sort"}


def test_list_images_returns_items_and_total(api_client: ApiClient, requests_mock) -> None:
    items = [{"image_id": "R-0001"}, {"image_id": "R-0002"}]
    requests_mock.get(_ROUTES.images(), json=_list_body(items, total=42), headers={"ETag": "etag-v1"})
    page = api_client.list_images(ListQuery(page_size=2))
    assert [i["image_id"] for i in page.items] == ["R-0001", "R-0002"]
    assert page.total == 42
    assert page.etag == "etag-v1"
    assert page.not_modified is False


def test_list_images_empty_200_is_not_304(api_client: ApiClient, requests_mock) -> None:
    requests_mock.get(_ROUTES.images(), json=_list_body([]), headers={"ETag": "etag-empty"})
    page = api_client.list_images(etag="etag-old")
    assert page.items == []
    assert page.total == 0
    assert page.not_modified is False
    assert page.etag == "etag-empty"


def test_list_images_304_sends_if_none_match(api_client: ApiClient, requests_mock) -> None:
    adapter = requests_mock.get(_ROUTES.images(), status_code=304, content=b"")
    page = api_client.list_images(etag="etag-v1")
    assert page.not_modified is True
    assert page.etag == "etag-v1"
    assert adapter.last_request.headers["If-None-Match"] == "etag-v1"


def test_list_query_rejects_page_size_over_api_max() -> None:
    with pytest.raises(ValueError):
        ListQuery(page_size=101)


# -----------------------------------------------------------------------
# get_image / get_image_file
# -----------------------------------------------------------------------

def test_get_image_success(api_client: ApiClient, requests_mock) -> None:
    image_id = "R-0001"
    requests_mock.get(_ROUTES.image(image_id), json={"image_id": image_id, "status": "FINAL_UPDATED"})
    assert api_client.get_image(image_id)["image_id"] == image_id


def test_get_image_not_found(api_client: ApiClient, requests_mock) -> None:
    requests_mock.get(_ROUTES.image("MISSING"), status_code=404)
    with pytest.raises(requests.HTTPError):
        api_client.get_image("MISSING")


def test_get_image_file_success(api_client: ApiClient, requests_mock) -> None:
    image_id = "R-0001"
    adapter = requests_mock.get(_ROUTES.image_file(image_id), content=b"\xff\xd8\xff")
    data = api_client.get_image_file(image_id, "original")
    assert data == b"\xff\xd8\xff"
    assert adapter.last_request.qs == {"variant": ["original"]}


def test_get_image_file_cache_shared_with_fork(api_client: ApiClient, requests_mock) -> None:
    adapter = requests_mock.get(_ROUTES.image_file("R-0001"), content=b"img")
    api_client.get_image_file("R-0001", "thumb")
    assert api_client.fork().get_image_file("R-0001", "thumb") == b"img"
    assert adapter.call_count == 1


# -----------------------------------------------------------------------
# ingest_image（取り込み）
# -----------------------------------------------------------------------

_INGEST_RESPONSE = {
    "image_id": "R-NEW",
    "status": "INGESTED",
    "quality_level": "UNKNOWN",
    "dedup_hit": False,
    "sha256": "a" * 64,
    "created_at": "2024-01-15T10:00:00+09:00",
}


def test_ingest_image_success(api_client: ApiClient, requests_mock) -> None:
    adapter = requests_mock.post(
        _ROUTES.ingest(),
        json=_INGEST_RESPONSE,
        status_code=201,
        headers={"Location": "/api/images/R-NEW"},
    )
    result = api_client.ingest_image(b"fakebytes", "UP-001", "receipt.jpg")
    assert result == _INGEST_RESPONSE
    assert adapter.last_request.headers["X-Upload-Id"] == "UP-001"


@pytest.mark.parametrize(
    ("filename", "mime"),
    [
        ("a.jpg", "image/jpeg"),
        ("a.JPEG", "image/jpeg"),
        ("a.png", "image/png"),
        ("a.pdf", "application/pdf"),
    ],
)
def test_ingest_image_sends_mime_by_filename(api_client: ApiClient, requests_mock, filename: str, mime: str) -> None:
    adapter = requests_mock.post(_ROUTES.ingest(), json=_INGEST_RESPONSE, status_code=201)
    api_client.ingest_image(b"data", "UP-1", filename)
    body = adapter.last_request.body
    assert f'name="image"; filename="{filename}"'.encode() in body
    assert f"Content-Type: {mime}".encode() in body


@pytest.mark.parametrize("filename", ["a.webp", "a.heic", "a.gif", "noext"])
def test_ingest_image_rejects_unsupported_type(api_client: ApiClient, requests_mock, filename: str) -> None:
    adapter = requests_mock.post(_ROUTES.ingest(), json=_INGEST_RESPONSE, status_code=201)
    with pytest.raises(UnsupportedUploadTypeError):
        api_client.ingest_image(b"data", "UP-1", filename)
    assert adapter.call_count == 0


# -----------------------------------------------------------------------
# move_to_dustbox / restore_from_dustbox（200 + JSON）
# -----------------------------------------------------------------------

def test_move_to_dustbox(api_client: ApiClient, requests_mock) -> None:
    requests_mock.post(_ROUTES.dustbox("R-0001"), json={"ok": True, "image_id": "R-0001"})
    assert api_client.move_to_dustbox("R-0001") == {"ok": True, "image_id": "R-0001"}


def test_restore_from_dustbox(api_client: ApiClient, requests_mock) -> None:
    requests_mock.delete(_ROUTES.dustbox("R-0001"), json={"ok": True, "image_id": "R-0001"})
    assert api_client.restore_from_dustbox("R-0001")["ok"] is True


# -----------------------------------------------------------------------
# finalize_receipt / revise_final_receipt
# -----------------------------------------------------------------------

def test_finalize_receipt(api_client: ApiClient, requests_mock) -> None:
    image_id = "R-0001"
    body = {"store_name": "コンビニA", "total_amount": 3200, "journal_entry": None}
    requests_mock.post(_ROUTES.finalize(image_id), json={"ok": True, "image_id": image_id})
    result = api_client.finalize_receipt(image_id, body)
    assert result["ok"] is True
    assert result["image_id"] == image_id
    assert requests_mock.last_request.json()["journal_entry"] is None


def test_revise_final_receipt_uses_put(api_client: ApiClient, requests_mock) -> None:
    image_id = "R-0001"
    requests_mock.put(_ROUTES.finalize(image_id), json={"ok": True, "image_id": image_id})
    result = api_client.revise_final_receipt(image_id, {"total_amount": 4000, "journal_entry": None})
    assert result["ok"] is True
    assert requests_mock.last_request.method == "PUT"


def test_reprocess_ocr(api_client: ApiClient, requests_mock) -> None:
    image_id = "R-0001"
    requests_mock.post(
        _ROUTES.ocr_reprocess(image_id),
        json={
            "ok": True,
            "image_id": image_id,
            "status": "OCR_DONE",
            "quality_level": "NO_PROBLEM",
            "ocr_failed": False,
        },
    )
    result = api_client.reprocess_ocr(image_id)
    assert result["status"] == "OCR_DONE"
    assert result["ocr_failed"] is False


# -----------------------------------------------------------------------
# set_duplicate / unset_duplicate / reverse_parent
# -----------------------------------------------------------------------

def test_set_duplicate(api_client: ApiClient, requests_mock) -> None:
    requests_mock.post(
        _ROUTES.duplicate("R-0002"),
        json={"ok": True, "image_id": "R-0002", "parent_id": "R-0001"},
    )
    result = api_client.set_duplicate("R-0002", "R-0001")
    assert result == {"ok": True, "image_id": "R-0002", "parent_id": "R-0001"}
    assert requests_mock.last_request.json() == {"parent_id": "R-0001"}


def test_unset_duplicate_sends_json_body_with_delete(api_client: ApiClient, requests_mock) -> None:
    requests_mock.delete(_ROUTES.duplicate("R-0002"), json={"ok": True, "image_id": "R-0002"})
    result = api_client.unset_duplicate("R-0002", "R-0001")
    assert result == {"ok": True, "image_id": "R-0002"}
    assert requests_mock.last_request.method == "DELETE"
    assert requests_mock.last_request.json() == {"parent_id": "R-0001"}


def test_reverse_parent(api_client: ApiClient, requests_mock) -> None:
    requests_mock.post(
        _ROUTES.reverse_parent(),
        json={"ok": True, "new_parent_id": "R-0002", "old_parent_id": "R-0001"},
    )
    result = api_client.reverse_parent("R-0001", "R-0002")
    assert result["ok"] is True
    assert result["new_parent_id"] == "R-0002"
    assert requests_mock.last_request.json() == {"old_parent_id": "R-0001", "new_parent_id": "R-0002"}


# -----------------------------------------------------------------------
# update_manual_quality（PATCH / 204）
# -----------------------------------------------------------------------

def test_update_manual_quality_patch_204(api_client: ApiClient, requests_mock) -> None:
    image_id = "R-0001"
    adapter = requests_mock.patch(_ROUTES.manual_quality(image_id), status_code=204, content=b"")
    assert api_client.update_manual_quality(image_id, True, False) is None
    assert adapter.last_request.method == "PATCH"
    assert json.loads(adapter.last_request.body) == {"is_receipt": True, "is_text_legible": False}


def test_update_manual_quality_404(api_client: ApiClient, requests_mock) -> None:
    requests_mock.patch(
        _ROUTES.manual_quality("MISSING"),
        status_code=404,
        json={"detail": {"code": "not_found", "message": "image not found"}},
    )
    with pytest.raises(requests.HTTPError):
        api_client.update_manual_quality("MISSING", True, True)


# -----------------------------------------------------------------------
# タイムアウト・通信失敗
# -----------------------------------------------------------------------

def test_requests_use_timeouts(api_client: ApiClient, requests_mock) -> None:
    requests_mock.get(_ROUTES.meta(), json={"version": "0.1.0"})
    requests_mock.post(_ROUTES.ingest(), json=_INGEST_RESPONSE, status_code=201)
    api_client.get_meta()
    assert requests_mock.request_history[-1].timeout == DEFAULT_TIMEOUT
    api_client.ingest_image(b"x", "UP-1", "a.png")
    assert requests_mock.request_history[-1].timeout == LONG_TIMEOUT


@pytest.mark.parametrize("exc", [requests.ConnectionError, requests.ConnectTimeout, requests.ReadTimeout])
def test_connection_failure_is_not_empty_list(api_client: ApiClient, requests_mock, exc) -> None:
    requests_mock.get(_ROUTES.images(), exc=exc)
    with pytest.raises(ApiConnectionError):
        api_client.list_images()
