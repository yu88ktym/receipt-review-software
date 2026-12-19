import pytest

from app.api.errors import ApiConnectionError
from app.api.listing import ListPage, ListQuery
from app.services.receipts_service import ReceiptFilters, ReceiptsService, to_api_datetime
from tests.mocks.mock_api_client import MockApiClient


@pytest.fixture
def mock_client() -> MockApiClient:
    return MockApiClient()


@pytest.fixture
def service(mock_client: MockApiClient) -> ReceiptsService:
    return ReceiptsService(mock_client)  # type: ignore[arg-type]


# -----------------------------------------------------------------------
# fetch_list / fetch_page — 基本取得
# -----------------------------------------------------------------------

def test_fetch_list_returns_all(service: ReceiptsService) -> None:
    items = service.fetch_list()
    assert len(items) == 6


def test_fetch_page_uses_api_total(service: ReceiptsService, mock_client: MockApiClient) -> None:
    page = service.fetch_page(page=2, page_size=4)
    assert page.total == 6
    assert page.num_pages == 2
    assert len(page.items) == 2
    query, _ = mock_client.list_calls[-1]
    assert (query.page, query.page_size) == (2, 4)


def test_fetch_page_default_sort_is_newest_first(service: ReceiptsService) -> None:
    ids = [i["image_id"] for i in service.fetch_page().items]
    assert ids[0] == "R-0006"
    assert ids[-1] == "R-0001"


def test_fetch_page_sort_asc(service: ReceiptsService) -> None:
    ids = [i["image_id"] for i in service.fetch_page({"sort": "asc"}).items]
    assert ids[0] == "R-0001"


def test_fetch_page_clamps_page_size_to_api_max(service: ReceiptsService, mock_client: MockApiClient) -> None:
    service.fetch_page(page_size=500)
    query, _ = mock_client.list_calls[-1]
    assert query.page_size == 100


def test_fetch_list_caches_result(service: ReceiptsService, mock_client: MockApiClient) -> None:
    service.fetch_list()
    calls = len(mock_client.list_calls)
    items = service.fetch_list()
    assert len(items) == 6
    assert len(mock_client.list_calls) == calls


# -----------------------------------------------------------------------
# フィルタは API のクエリとして渡す
# -----------------------------------------------------------------------

def test_fetch_list_filter_status(service: ReceiptsService, mock_client: MockApiClient) -> None:
    items = service.fetch_list(status="FINAL_UPDATED")
    assert [i["image_id"] for i in items] == ["R-0001"]
    query, _ = mock_client.list_calls[-1]
    assert query.status == "FINAL_UPDATED"


def test_fetch_list_filter_status_no_match(service: ReceiptsService) -> None:
    assert service.fetch_list(status="NOT_RECEIPT_SUSPECT") == []


def test_fetch_list_filter_quality(service: ReceiptsService) -> None:
    items = service.fetch_list(quality_level="NO_PROBLEM")
    assert {i["image_id"] for i in items} == {"R-0001", "R-0005", "R-0006"}


def test_fetch_list_keyword_is_ocr_text_query(service: ReceiptsService, mock_client: MockApiClient) -> None:
    """キーワードは API の q（OCR本文の部分一致）として送る。"""
    items = service.fetch_list(keyword="コンビニ")
    assert [i["image_id"] for i in items] == ["R-0001"]
    query, _ = mock_client.list_calls[-1]
    assert query.q == "コンビニ"


def test_fetch_list_keyword_does_not_match_image_id(service: ReceiptsService) -> None:
    assert service.fetch_list(keyword="R-0003") == []


def test_fetch_list_filter_since(service: ReceiptsService) -> None:
    items = service.fetch_list(since="2024-01-18")
    assert {i["image_id"] for i in items} == {"R-0004", "R-0005", "R-0006"}


def test_fetch_list_filter_until_includes_whole_day(service: ReceiptsService) -> None:
    """until の日付当日（日本時間 10:00 作成）も含まれる。"""
    items = service.fetch_list(until="2024-01-16")
    assert {i["image_id"] for i in items} == {"R-0001", "R-0002"}


def test_fetch_list_filter_date_range(service: ReceiptsService) -> None:
    items = service.fetch_list(since="2024-01-16", until="2024-01-17")
    assert {i["image_id"] for i in items} == {"R-0002", "R-0003"}


def test_to_api_datetime_uses_tokyo_day_bounds() -> None:
    assert to_api_datetime("2024-01-16") == "2024-01-16T00:00:00+09:00"
    assert to_api_datetime("2024-01-16", end_of_day=True) == "2024-01-16T23:59:59.999999+09:00"
    assert to_api_datetime("2024-01-16T12:00:00+09:00") == "2024-01-16T12:00:00+09:00"
    assert to_api_datetime(None) is None


def test_filters_from_sidebar_mapping() -> None:
    filters = ReceiptFilters.from_mapping(
        {"keyword": "合計", "status": None, "exclude_duplicates": True, "until": "2024-01-17", "page_size": 30}
    )
    query = filters.to_query(page=3, page_size=30)
    assert query.q == "合計"
    assert query.exclude_dup is True
    assert query.until == "2024-01-17T23:59:59.999999+09:00"
    assert (query.page, query.page_size) == (3, 30)


def test_fetch_list_exclude_duplicates(service: ReceiptsService, mock_client: MockApiClient) -> None:
    items = service.fetch_list(exclude_duplicates=True)
    ids = {i["image_id"] for i in items}
    assert "R-0004" not in ids
    assert "R-0003" in ids
    query, _ = mock_client.list_calls[-1]
    assert query.exclude_dup is True


def test_fetch_list_exclude_duplicates_removes_child_even_without_dedup_hit(mock_client: MockApiClient) -> None:
    item = next(i for i in mock_client._images if i["image_id"] == "R-0004")
    item["dedup_hit"] = False
    service = ReceiptsService(mock_client)  # type: ignore[arg-type]
    ids = {i["image_id"] for i in service.fetch_list(exclude_duplicates=True)}
    assert "R-0004" not in ids


# -----------------------------------------------------------------------
# fetch_all — 全ページ取得
# -----------------------------------------------------------------------

def test_fetch_all_reads_every_page(mock_client: MockApiClient) -> None:
    for n in range(230):
        mock_client.ingest_image(f"img-{n}".encode(), f"UP-{n}", "a.jpg")
    service = ReceiptsService(mock_client)  # type: ignore[arg-type]
    items = service.fetch_all()
    assert len(items) == 236
    assert len({i["image_id"] for i in items}) == 236
    pages = [q.page for q, _ in mock_client.list_calls]
    assert pages == [1, 2, 3]
    assert all(q.page_size == 100 for q, _ in mock_client.list_calls)


# -----------------------------------------------------------------------
# ETag / 304 / 200 の空一覧
# -----------------------------------------------------------------------

class _ScriptedClient:
    """list_images の応答を順に返すテスト用ダブル。"""

    def __init__(self, responses: list[ListPage]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[ListQuery, str]] = []

    def list_images(self, query: ListQuery | None = None, etag: str = "") -> ListPage:
        self.calls.append((query or ListQuery(), etag))
        return self._responses.pop(0)

    def get_image(self, image_id: str) -> dict:
        raise AssertionError("not used")


def test_force_refresh_sends_etag_and_reuses_cache_on_304() -> None:
    client = _ScriptedClient([
        ListPage(items=[{"image_id": "A"}], total=1, etag="e1"),
        ListPage(etag="e1", not_modified=True),
    ])
    service = ReceiptsService(client)  # type: ignore[arg-type]
    service.fetch_page(page_size=20)
    page = service.fetch_page(page_size=20, force_refresh=True)
    assert [i["image_id"] for i in page.items] == ["A"]
    assert page.total == 1
    assert client.calls[1][1] == "e1"


def test_empty_200_clears_cache() -> None:
    client = _ScriptedClient([
        ListPage(items=[{"image_id": "A"}], total=1, etag="e1"),
        ListPage(items=[], total=0, etag="e-empty"),
        ListPage(etag="e-empty", not_modified=True),
    ])
    service = ReceiptsService(client)  # type: ignore[arg-type]
    service.fetch_page(page_size=20)
    assert service.fetch_page(page_size=20, force_refresh=True).items == []
    # 次の 304 でも空のキャッシュが再利用され、古い A は復活しない
    page = service.fetch_page(page_size=20, force_refresh=True)
    assert page.items == []
    assert page.total == 0
    assert client.calls[2][1] == "e-empty"


def test_etag_is_kept_per_query_and_page() -> None:
    client = _ScriptedClient([
        ListPage(items=[{"image_id": "A"}], total=2, etag="p1"),
        ListPage(items=[{"image_id": "B"}], total=2, page=2, etag="p2"),
        ListPage(items=[{"image_id": "C"}], total=1, etag="s1"),
        ListPage(etag="p2", not_modified=True),
    ])
    service = ReceiptsService(client)  # type: ignore[arg-type]
    service.fetch_page(page=1, page_size=1)
    service.fetch_page(page=2, page_size=1)
    service.fetch_page({"status": "OCR_DONE"}, page=1, page_size=1)
    page = service.fetch_page(page=2, page_size=1, force_refresh=True)
    assert [i["image_id"] for i in page.items] == ["B"]
    assert [etag for _, etag in client.calls] == ["", "", "", "p2"]


def test_304_without_cache_refetches_unconditionally() -> None:
    client = _ScriptedClient([
        ListPage(etag="x", not_modified=True),
        ListPage(items=[{"image_id": "A"}], total=1, etag="e1"),
    ])
    service = ReceiptsService(client)  # type: ignore[arg-type]
    page = service.fetch_page(page_size=20, force_refresh=True)
    assert [i["image_id"] for i in page.items] == ["A"]
    assert [etag for _, etag in client.calls] == ["", ""]


def test_mock_returns_304_when_data_unchanged(service: ReceiptsService, mock_client: MockApiClient) -> None:
    service.fetch_page()
    first_etag = service._pages[ListQuery(page_size=50)].etag
    service.fetch_page(force_refresh=True)
    assert mock_client.list_calls[-1][1] == first_etag
    mock_client.move_to_dustbox("R-0001")
    page = service.fetch_page(force_refresh=True)
    assert next(i for i in page.items if i["image_id"] == "R-0001")["status"] == "DROPPED"


def test_connection_error_is_raised_not_empty() -> None:
    class _Down:
        def list_images(self, query=None, etag=""):
            raise ApiConnectionError("down")

    service = ReceiptsService(_Down())  # type: ignore[arg-type]
    with pytest.raises(ApiConnectionError):
        service.fetch_page()


# -----------------------------------------------------------------------
# invalidate_cache
# -----------------------------------------------------------------------

def test_invalidate_cache_forces_reload_without_etag(service: ReceiptsService, mock_client: MockApiClient) -> None:
    service.fetch_list()
    service.invalidate_cache()
    items = service.fetch_list()
    assert len(items) == 6
    assert mock_client.list_calls[-1][1] == ""


# -----------------------------------------------------------------------
# get_receipt（詳細の再取得）
# -----------------------------------------------------------------------

def test_get_receipt_found_in_cache(service: ReceiptsService, mock_client: MockApiClient) -> None:
    service.fetch_list()
    calls = len(mock_client.list_calls)
    item = service.get_receipt("R-0001")
    assert item is not None
    assert item["image_id"] == "R-0001"
    assert len(mock_client.list_calls) == calls


def test_get_receipt_from_api_if_no_cache_has_thick_fields(mock_client: MockApiClient) -> None:
    svc = ReceiptsService(mock_client)  # type: ignore[arg-type]
    item = svc.get_receipt("R-0002")
    assert item is not None
    assert item["image_id"] == "R-0002"
    # 単体詳細には無い OCR 結果を一覧から補う
    assert item["ocr_receipt_info"]["store_name"] == "スーパーB"
    assert item["ocr_text"]
    query, _ = mock_client.list_calls[-1]
    assert query.since == query.until == "2024-01-16T10:00:00+09:00"


def test_get_receipt_force_refresh_returns_latest(service: ReceiptsService, mock_client: MockApiClient) -> None:
    service.fetch_list()
    mock_client.finalize_receipt("R-0002", {"purchased_at": "2024-01-15", "total_amount": 1600,
                                            "store_name": "スーパーB", "payment_method": "現金",
                                            "journal_entry": None})
    item = service.get_receipt("R-0002", force_refresh=True)
    assert item is not None
    assert item["status"] == "FINAL_UPDATED"
    assert item["final_receipt"]["total_amount"] == 1600


def test_get_receipt_not_found(service: ReceiptsService) -> None:
    assert service.get_receipt("NONEXISTENT") is None


def test_get_receipt_connection_error_is_raised() -> None:
    class _Down:
        def get_image(self, image_id):
            raise ApiConnectionError("down")

    with pytest.raises(ApiConnectionError):
        ReceiptsService(_Down()).get_receipt("R-0001")  # type: ignore[arg-type]
