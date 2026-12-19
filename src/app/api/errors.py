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


def extract_api_error_detail(
    exc: requests.HTTPError,
) -> tuple[str, str, dict[str, object]]:
    """HTTPError から API の ``{"detail": {"code", "message", "details"}}`` を取り出す。"""
    try:
        if exc.response is None:
            return "unknown", str(exc), {}
        detail = exc.response.json().get("detail", {})
        if isinstance(detail, dict):
            code = str(detail.get("code", "unknown"))
            message = str(detail.get("message", str(exc)))
            details = detail.get("details", {})
            if isinstance(details, dict):
                return code, message, details
            return code, message, {}
        return "unknown", str(detail), {}
    except Exception:
        return "unknown", str(exc), {}


def extract_api_error(exc: requests.HTTPError) -> str:
    """HTTPError を ``[code] message (k=v, ...)`` 形式の表示用文字列にする。"""
    code, message, details = extract_api_error_detail(exc)
    error_text = f"[{code}] {message}"
    if details:
        details_str = ", ".join(f"{k}={repr(v)}" for k, v in details.items())
        error_text += f" ({details_str})"
    return error_text


def describe_api_error(exc: BaseException) -> str:
    """通信失敗・HTTP エラー・その他を区別した表示用メッセージを返す。"""
    if isinstance(exc, ApiConnectionError):
        return f"ローカルAPIに接続できません。\n{exc}"
    if isinstance(exc, requests.HTTPError):
        return extract_api_error(exc)
    return str(exc) or type(exc).__name__
