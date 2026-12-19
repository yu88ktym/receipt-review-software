"""GUI→ローカルAPI 通信のエラー型。

通信失敗（接続不可・タイムアウト）は業務データの「0件」と区別できるよう、
必ず例外として呼び出し側へ伝える。HTTP エラー応答は従来どおり
``requests.HTTPError`` を送出する。
"""
from __future__ import annotations

import requests


class ApiConnectionError(requests.ConnectionError):
    """ローカルAPIへ接続できない、または応答がタイムアウトした。"""

    def __init__(self, message: str, *, url: str | None = None) -> None:
        super().__init__(message)
        self.url = url


class UnsupportedUploadTypeError(ValueError):
    """アップロード対象のファイル種別がAPIの受付対象外。"""
