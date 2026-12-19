import pytest
import requests_mock as req_mock_module

from app.api.client import ApiClient

# テストは実際の接続先や .env に依存させない
TEST_API_BASE = "http://127.0.0.1:8001"


@pytest.fixture
def api_client() -> ApiClient:
    """テスト用 ApiClient インスタンスを返す。"""
    return ApiClient(TEST_API_BASE)


@pytest.fixture
def requests_mock():
    """requests_mock アダプタのフィクスチャ。"""
    with req_mock_module.Mocker() as m:
        yield m
