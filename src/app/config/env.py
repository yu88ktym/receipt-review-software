"""旧import互換の接続設定。新しいコードは :mod:`app.config.connection` を使う。

GUI はクラウドの API_BASE_URL / API_KEY を読まない。
"""
from app.config.connection import load_connection_config

_config = load_connection_config()

# ローカルAPIのベースURL（既定 http://127.0.0.1:8001）
API_BASE = _config.base_url

# USE_MOCK=true（または RECEIPT_LOCAL_API_MODE=mock）のとき MockApiClient を使用する
USE_MOCK: bool = _config.use_mock
