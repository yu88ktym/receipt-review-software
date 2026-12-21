"""GUI → ローカルAPI → クラウド（テスト用ダブル）の通信テスト。

ローカルAPI本体（``src/local_api/main.py``）は利用者が自習で実装する。

- 本体が無い間、または ``GET /health`` が無い（404）間は、ローカルAPIを起動するテストを「未実装」としてスキップする。
- 本体があれば GUI 側の ``LocalApiManager`` で実際に子プロセスとして起動し、``GET /health`` を検証する。
- ``/api/...`` の中継は、ローカルAPIの ``/openapi.json`` にそのルートが無い間は「未実装のルート」として
  スキップし、実装されると自動で検証する（実装済みで契約と違えば失敗する）。

クラウドは ``tests/doubles/cloud_api.py`` のダブルで、本番には接続しない。

合意済みの契約（``src/local_api/README.md``）:

- ``GET /health`` → ``{"ok": true, "service": "receipt-local-api"}``。クラウドへの接続を待たない。
- 中継先はローカルAPI側で ``RECEIPT_UPSTREAM_URL`` / ``RECEIPT_UPSTREAM_API_KEY`` から読む。
"""
from __future__ import annotations

import json
import os
import re
import socket
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from app.api.client import ApiClient
from app.api.listing import ListQuery
from app.runtime.local_api import (
    PROBE_TIMEOUT,
    SRC_DIR,
    LocalApiManager,
    LocalApiNotImplementedError,
)
from app.shared.config.connection import LOCAL_API_SERVICE_NAME, ConnectionConfig
from tests.doubles.cloud_api import API_KEY, CloudDouble

LOCAL_API_MAIN = SRC_DIR / "local_api" / "main.py"
NOT_IMPLEMENTED_REASON = "ローカルAPI本体（src/local_api/main.py）が未実装のため、GUI→ローカルAPI→クラウドの通信テストは実行しない"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _upstream_env(cloud_url: str) -> dict[str, str]:
    return {**os.environ, "RECEIPT_UPSTREAM_URL": cloud_url, "RECEIPT_UPSTREAM_API_KEY": API_KEY}


def _session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    return session


def _start_local_api(upstream_url: str, tmp_path: Path) -> LocalApiManager:
    if not LOCAL_API_MAIN.is_file():
        pytest.skip(NOT_IMPLEMENTED_REASON)
    pytest.importorskip("uvicorn", reason="ローカルAPIの起動に uvicorn が必要")
    manager = LocalApiManager(
        ConnectionConfig(port=_free_port()), env=_upstream_env(upstream_url), log_path=tmp_path / "local_api.log",
    )
    try:
        manager.ensure_running()
    except LocalApiNotImplementedError as exc:
        # GET /health がまだ無い（404）。GUI と同じく未実装として扱う
        manager.stop()
        pytest.skip(f"{exc}（実装すると自動で検証します）")
    except BaseException:
        manager.stop()
        raise
    return manager


def _route_pattern(template: str) -> re.Pattern[str]:
    """OpenAPI のパス（``/api/images/{image_id}``）を正規表現にする。

    パラメータは1セグメントに一致させる。末尾のパラメータは ``{path:path}`` のような
    まとめて中継するルートも考えて、残り全体に一致させる。
    """
    parts = re.split(r"(\{[^}]+\})", template)
    last_param = max((i for i, part in enumerate(parts) if part.startswith("{")), default=-1)
    trailing = "".join(parts[last_param + 1:]) if last_param >= 0 else None
    regex = ""
    for i, part in enumerate(parts):
        if part.startswith("{"):
            regex += ".+" if i == last_param and not trailing else "[^/]+"
        else:
            regex += re.escape(part)
    return re.compile(regex)


def _implemented_routes(base_url: str) -> list[tuple[str, re.Pattern[str]]] | None:
    """ローカルAPIの ``/openapi.json`` から実装済みルートを返す。取得できなければ None。"""
    try:
        response = _session().get(f"{base_url}/openapi.json", timeout=5)
        response.raise_for_status()
        paths = response.json()["paths"]
        return [
            (method.upper(), _route_pattern(template))
            for template, operations in paths.items()
            for method in operations
        ]
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        return None


def require_routes(local_api: LocalApiManager, *routes: tuple[str, str]) -> None:
    """未実装のルートがあれば、その名前を理由にしてスキップする。

    ``/openapi.json`` が無い（FastAPI 以外・無効化）場合は判定せず、そのまま検証する。
    """
    implemented = _implemented_routes(local_api.base_url)
    if implemented is None:
        return
    missing = [
        f"{method} {path}"
        for method, path in routes
        if not any(method == m and pattern.fullmatch(path) for m, pattern in implemented)
    ]
    if missing:
        pytest.skip(f"ローカルAPI本体に未実装のルート: {', '.join(missing)}（実装すると自動で検証します）")


@pytest.fixture
def cloud() -> Iterator[CloudDouble]:
    with CloudDouble() as double:
        yield double


@pytest.fixture
def local_api(cloud: CloudDouble, tmp_path: Path) -> Iterator[LocalApiManager]:
    manager = _start_local_api(cloud.url, tmp_path)
    yield manager
    manager.stop()


@pytest.fixture
def hanging_upstream() -> Iterator[str]:
    """接続は受け付けるが応答しないクラウド（応答待ちが続く状態）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"


def test_route_pattern_matches_templates_and_catch_all() -> None:
    assert _route_pattern("/api/images/{image_id}/manual-quality").fullmatch("/api/images/IMG-1/manual-quality")
    assert not _route_pattern("/api/images/{image_id}").fullmatch("/api/images")
    assert not _route_pattern("/images/{image_id}").fullmatch("/api/images/IMG-1")
    assert _route_pattern("/api/{path}").fullmatch("/api/images/IMG-1/manual-quality")
    assert _route_pattern("/api/images/{image_id}/ocr:reprocess").fullmatch("/api/images/IMG-1/ocr:reprocess")


def test_require_routes_skips_only_missing_routes(requests_mock) -> None:
    api = SimpleNamespace(base_url="http://127.0.0.1:9")
    requests_mock.get(
        "http://127.0.0.1:9/openapi.json",
        json={"paths": {"/health": {"get": {}}, "/api/meta": {"get": {}}, "/images/{image_id}": {"get": {}}}},
    )

    require_routes(api, ("GET", "/api/meta"))  # 実装済みなら検証へ進む
    with pytest.raises(pytest.skip.Exception, match=r"未実装のルート: GET /api/images, PATCH /api/images/IMG-1/manual-quality"):
        require_routes(api, ("GET", "/api/meta"), ("GET", "/api/images"), ("PATCH", "/api/images/IMG-1/manual-quality"))
    with pytest.raises(pytest.skip.Exception, match="GET /api/images/IMG-1"):
        require_routes(api, ("GET", "/api/images/IMG-1"))  # /api の付かないルートは別物


def test_require_routes_checks_everything_without_openapi(requests_mock) -> None:
    # OpenAPI が無いときは未実装と判定せず、そのまま検証させる（失敗を隠さない）
    requests_mock.get("http://127.0.0.1:9/openapi.json", status_code=404)
    require_routes(SimpleNamespace(base_url="http://127.0.0.1:9"), ("GET", "/api/images"))


def test_health_identity_without_waiting_for_cloud(hanging_upstream: str, tmp_path: Path) -> None:
    # クラウドが応答しなくても、ローカルAPIは起動して /health をすぐ返す
    manager = _start_local_api(hanging_upstream, tmp_path)
    try:
        started = time.monotonic()
        response = _session().get(f"{manager.base_url}/health", timeout=PROBE_TIMEOUT)
        elapsed = time.monotonic() - started
    finally:
        manager.stop()

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["service"] == LOCAL_API_SERVICE_NAME
    assert elapsed < PROBE_TIMEOUT


def test_meta_is_relayed(local_api: LocalApiManager) -> None:
    require_routes(local_api, ("GET", "/api/meta"))
    assert ApiClient(local_api.base_url).get_meta()["version"] == "test"


def test_list_is_relayed_with_query_api_key_and_etag(local_api: LocalApiManager, cloud: CloudDouble) -> None:
    require_routes(local_api, ("GET", "/api/images"))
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
    require_routes(local_api, ("PATCH", "/api/images/IMG-1/manual-quality"))
    ApiClient(local_api.base_url).update_manual_quality("IMG-1", is_receipt=True, is_text_legible=False)
    relayed = [r for r in cloud.requests if r.method == "PATCH"][-1]
    assert relayed.path == "/api/images/IMG-1/manual-quality"
    assert json.loads(relayed.body) == {"is_receipt": True, "is_text_legible": False}


def test_cloud_outage_is_an_error_not_an_empty_list(local_api: LocalApiManager, cloud: CloudDouble) -> None:
    require_routes(local_api, ("GET", "/api/images"))
    client = ApiClient(local_api.base_url)
    assert client.list_images(ListQuery()).total == 3  # 中継できることを先に確認する

    cloud.close()
    with pytest.raises(requests.RequestException):
        client.list_images(ListQuery())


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
