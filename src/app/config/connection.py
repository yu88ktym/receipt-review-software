"""GUI → ローカルAPI の接続設定。

GUI はローカルAPI（既定 ``http://127.0.0.1:8001``）にのみ接続し、
クラウドの URL・APIキーは扱わない（それらはローカルAPI側の設定）。

接続モード（``RECEIPT_LOCAL_API_MODE``）:

- ``managed``（既定）: GUI がローカルAPIを子プロセスとして起動・停止する。
- ``external``: 利用者が手動で起動したローカルAPIへ接続する（明示設定時のみ）。
- ``mock``: 通信せずインメモリのモックを使う。``USE_MOCK=true`` でも選択できる。
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

LOCAL_API_HOST = "127.0.0.1"
DEFAULT_LOCAL_API_PORT = 8001
LOCAL_API_SERVICE_NAME = "receipt-local-api"

MODE_MANAGED = "managed"
MODE_EXTERNAL = "external"
MODE_MOCK = "mock"
_MODES = (MODE_MANAGED, MODE_EXTERNAL, MODE_MOCK)

# GUI が読む設定キー。クラウド用の API_BASE_URL / API_KEY は読まない。
GUI_ENV_KEYS = ("USE_MOCK", "RECEIPT_LOCAL_PORT", "RECEIPT_LOCAL_API_MODE")

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


@dataclass(frozen=True)
class ConnectionConfig:
    mode: str = MODE_MANAGED
    host: str = LOCAL_API_HOST
    port: int = DEFAULT_LOCAL_API_PORT

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def use_mock(self) -> bool:
        return self.mode == MODE_MOCK


def read_gui_env(environ: Mapping[str, str] | None = None, env_file: Path | None = _ENV_FILE) -> dict[str, str]:
    """GUI 用のキーだけを .env と環境変数から読む（環境変数が優先。os.environ は変更しない）。"""
    values: dict[str, str] = {}
    if env_file is not None and env_file.exists():
        for key, value in dotenv_values(env_file).items():
            if key in GUI_ENV_KEYS and value is not None:
                values[key] = value
    source = os.environ if environ is None else environ
    for key in GUI_ENV_KEYS:
        if key in source:
            values[key] = source[key]
    return values


def parse_port(value: object) -> int:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"ローカルAPIのポート番号が不正です: {value!r}") from None
    if not 1024 <= port <= 65535:
        raise ValueError(f"ローカルAPIのポート番号は 1024〜65535: {port}")
    return port


def load_connection_config(
    values: Mapping[str, str] | None = None,
    settings: Mapping[str, object] | None = None,
) -> ConnectionConfig:
    """環境変数（.env 含む）→ 利用者設定 → 既定値 の順で接続設定を決める。"""
    values = read_gui_env() if values is None else values
    settings = settings or {}

    mode = str(values.get("RECEIPT_LOCAL_API_MODE") or settings.get("local_api_mode") or MODE_MANAGED).strip().lower()
    if str(values.get("USE_MOCK", "")).strip().lower() == "true":
        mode = MODE_MOCK
    if mode not in _MODES:
        raise ValueError(f"RECEIPT_LOCAL_API_MODE は {', '.join(_MODES)} のいずれか: {mode!r}")

    raw_port = values.get("RECEIPT_LOCAL_PORT") or settings.get("local_api_port") or DEFAULT_LOCAL_API_PORT
    return ConnectionConfig(mode=mode, port=parse_port(raw_port))
