"""GUI → ローカルAPI → クラウド（テスト用ダブル）の通信テスト。

ローカルAPI本体（``src/local_api/main.py``）は利用者が実装する。未実装の間はスキップし、
実装されると GUI 側の ``LocalApiManager`` で実際に子プロセスとして起動して検証する。
クラウドは ``tests/doubles/cloud_api.py`` のダブルで、本番には接続しない。

ローカルAPIへ渡す中継先の設定名は README の案（``RECEIPT_UPSTREAM_URL`` / ``RECEIPT_UPSTREAM_API_KEY``）。
別の名前にした場合は ``_upstream_env`` を合わせて変更する。
"""
from __future__ import annotations

import json
import os
import socket
from pathlib import Path

import pytest
import requests

from app.api.client import ApiClient
from app.api.listing import ListQuery
from app.runtime.local_api import SRC_DIR, LocalApiManager
from app.shared.config.connection import ConnectionConfig
from tests.doubles.cloud_api import API_KEY, CloudDouble

LOCAL_API_MAIN = SRC_DIR / "local_api" / "main.py"

pytestmark = pytest.mark.skipif(
    not LOCAL_API_MAIN.is_file(),
    reason="ローカルAPI本体（src/local_api/main.py）が未実装のため、GUI→ローカルAPI→クラウドの通信テストは実行しない",
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _upstream_env(cloud_url: str) -> dict[str, str]:
    return {**os.environ, "RECEIPT_UPSTREAM_URL": cloud_url, "RECEIPT_UPSTREAM_API_KEY": API_KEY}


@pytest.fixture
def cloud():
    with CloudDouble() as double:
        yield double


@pytest.fixture
def local_api(cloud: CloudDouble, tmp_path: Path):
    pytest.importorskip("uvicorn", reason="ローカルAPIの起動に uvicorn が必要")
    manager = LocalApiManager(
        ConnectionConfig(port=_free_port()), env=_upstream_env(cloud.url), log_path=tmp_path / "local_api.log",
    )
    manager.ensure_running()
    yield manager
    manager.stop()


def test_list_is_relayed_with_query_api_key_and_etag(local_api: LocalApiManager, cloud: CloudDouble) -> None:
    client = ApiClient(local_api.base_url)
    query = ListQuery(page=1, page_size=2, status="OCR_DONE", exclude_dup=True)

    page = client.list_images(query)

    assert [i["image_id"] for i in page.items] == ["IMG-1", "IMG-2"]
    assert page.total == 3 and page.etag
    relayed = [r for r in cloud.requests if r.path == "/api/images"][-1]
    assert relayed.query == query.to_params()
    assert relayed.headers.get("x-api-key") == API_KEY  # キーはローカルAPIが付ける

    again = client.list_images(query, etag=page.etag)
    assert again.not_modified and again.items == []


def test_manual_quality_patch_returns_204(local_api: LocalApiManager, cloud: CloudDouble) -> None:
    ApiClient(local_api.base_url).update_manual_quality("IMG-1", is_receipt=True, is_text_legible=False)
    relayed = [r for r in cloud.requests if r.method == "PATCH"][-1]
    assert relayed.path == "/api/images/IMG-1/manual-quality"
    assert json.loads(relayed.body) == {"is_receipt": True, "is_text_legible": False}


def test_meta_and_health_are_served(local_api: LocalApiManager) -> None:
    client = ApiClient(local_api.base_url)
    assert client.get_health()["service"] == "receipt-local-api"
    assert client.get_meta()["version"] == "test"


def test_cloud_outage_is_an_error_not_an_empty_list(local_api: LocalApiManager, cloud: CloudDouble) -> None:
    cloud.close()
    with pytest.raises(requests.RequestException):
        ApiClient(local_api.base_url).list_images(ListQuery())


# -----------------------------------------------------------------------
# 本番クラウド（明示したときだけ: pytest -m live、RECEIPT_LIVE_TEST=1）
# -----------------------------------------------------------------------

@pytest.mark.live
@pytest.mark.skipif(os.environ.get("RECEIPT_LIVE_TEST") != "1", reason="RECEIPT_LIVE_TEST=1 のときだけ本番に接続する")
def test_live_read_only_through_local_api(tmp_path: Path) -> None:
    """ローカルAPI自身の設定（中継先URL・キー）で本番へ読み取りのみ行う。"""
    pytest.importorskip("uvicorn")
    manager = LocalApiManager(ConnectionConfig(port=_free_port()), log_path=tmp_path / "local_api.log")
    manager.ensure_running()
    try:
        client = ApiClient(manager.base_url)
        assert client.get_meta()
        page = client.list_images(ListQuery(page=1, page_size=1))
        assert page.total >= len(page.items)
    finally:
        manager.stop()
