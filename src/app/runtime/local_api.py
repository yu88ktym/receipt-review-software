"""GUI 側のローカルAPI子プロセス管理（起動・死活確認・停止）。

ローカルAPI本体（``src/local_api``）は利用者が実装する。GUI は次の契約だけを前提にする。

- 起動: ``python -m uvicorn local_api.main:app --app-dir <src> --host 127.0.0.1 --port <port>``
- 死活確認: ``GET /health`` → ``{"ok": true, "service": "receipt-local-api"}``（クラウドへの接続を待たずに返す）
- クラウドの URL・APIキーはローカルAPI側の設定。GUI は読まず、子プロセスへも追加しない。

``managed`` モードでは、指定ポートが既に使われていれば（ローカルAPIの応答であっても）接続しない。
手動起動のAPIを使う場合は ``external`` モードを明示し、識別が一致したときだけ接続する。
停止するのは自分が起動した子プロセスだけ。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import requests

from app.shared.config.connection import (
    LOCAL_API_SERVICE_NAME,
    MODE_EXTERNAL,
    MODE_MOCK,
    ConnectionConfig,
)
from app.shared.config.paths import user_data_dir

SRC_DIR = Path(__file__).resolve().parents[2]
LOCAL_API_APP = "local_api.main:app"
HEALTH_PATH = "/health"
PROBE_TIMEOUT = 1.0
STARTUP_TIMEOUT = 20.0
STOP_TIMEOUT = 5.0
LOG_FILENAME = "local_api.log"
HEALTH_TIMEOUT_HINT = "/health はクラウドへの接続を待たずにすぐ返してください（src/local_api/README.md の契約）。"
HEALTH_MISSING_HINT = (
    'src/local_api/README.md の契約どおり、{"ok": true, "service": "receipt-local-api"} を返す GET /health を実装してください。'
)
_LOG_TAIL_CHARS = 1500


class LocalApiError(RuntimeError):
    """ローカルAPIを利用できない。メッセージはそのまま画面に表示できる文面にする。"""


class LocalApiNotImplementedError(LocalApiError):
    """ローカルAPI本体（``local_api.main:app``）がまだ無い。"""


class LocalApiPortInUseError(LocalApiError):
    """起動しようとしたポートを別のプロセスが使っている。"""


class LocalApiStartupError(LocalApiError):
    """子プロセスを起動したが、ローカルAPIとして応答しなかった。"""


class LocalApiUnavailableError(LocalApiError):
    """手動起動（external）のローカルAPIに接続できない、または識別が一致しない。"""


@dataclass(frozen=True)
class HealthStatus:
    reachable: bool
    ok: bool = False
    service: str | None = None
    detail: str = ""
    timed_out: bool = False
    status_code: int | None = None

    @property
    def is_local_api(self) -> bool:
        return self.ok and self.service == LOCAL_API_SERVICE_NAME

    @property
    def health_missing(self) -> bool:
        return self.status_code == 404


def probe_health(base_url: str, *, timeout: float = PROBE_TIMEOUT) -> HealthStatus:
    """``GET /health`` で応答元を確認する（プロキシ設定は使わない）。"""
    with requests.Session() as session:
        session.trust_env = False
        try:
            response = session.get(f"{base_url}{HEALTH_PATH}", timeout=timeout)
        except requests.ReadTimeout:
            return HealthStatus(reachable=True, detail="応答がタイムアウトしました", timed_out=True)
        except requests.RequestException as exc:
            return HealthStatus(reachable=False, detail=type(exc).__name__)
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return HealthStatus(
            reachable=True, detail=f"HTTP {response.status_code}（想定外の応答）", status_code=response.status_code,
        )
    service = body.get("service")
    return HealthStatus(
        reachable=True,
        ok=response.ok and body.get("ok") is True,
        service=service if isinstance(service, str) else None,
        detail=f"HTTP {response.status_code} service={service!r}",
        status_code=response.status_code,
    )


def port_accepts_connections(host: str, port: int, *, timeout: float = 0.5) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


class LocalApiManager:
    """ローカルAPIの子プロセスを起動・確認・停止する。メソッドはワーカースレッドから呼んでよい。"""

    def __init__(
        self,
        config: ConnectionConfig,
        *,
        command: Sequence[str] | None = None,
        app_dir: Path = SRC_DIR,
        env: Mapping[str, str] | None = None,
        log_path: Path | None = None,
        startup_timeout: float = STARTUP_TIMEOUT,
        poll_interval: float = 0.2,
        probe: Callable[[str], HealthStatus] = probe_health,
        port_in_use: Callable[[str, int], bool] = port_accepts_connections,
        popen: Callable[..., subprocess.Popen] = subprocess.Popen,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._custom_command = list(command) if command is not None else None
        self._app_dir = app_dir
        self._env = env
        self._log_path = log_path
        self._startup_timeout = startup_timeout
        self._poll_interval = poll_interval
        self._probe = probe
        self._port_in_use = port_in_use
        self._popen = popen
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._log_offset = 0
        self._stopped = False

    @property
    def config(self) -> ConnectionConfig:
        return self._config

    @property
    def base_url(self) -> str:
        return self._config.base_url

    @property
    def log_path(self) -> Path:
        return self._log_path or user_data_dir() / "logs" / LOG_FILENAME

    @property
    def owns_running_process(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    def command(self) -> list[str]:
        if self._custom_command is not None:
            return list(self._custom_command)
        return [
            sys.executable, "-m", "uvicorn", LOCAL_API_APP,
            "--app-dir", str(self._app_dir),
            "--host", self._config.host,
            "--port", str(self._config.port),
        ]

    def is_implemented(self) -> bool:
        if self._custom_command is not None:
            return True
        package = self._app_dir / "local_api"
        return (package / "main.py").is_file() or (package / "main" / "__init__.py").is_file()

    # ------------------------------------------------------------------
    # 起動・確認
    # ------------------------------------------------------------------

    def ensure_running(self) -> HealthStatus | None:
        """接続モードに応じてローカルAPIを使える状態にする。GUI スレッドからは呼ばない。"""
        if self._config.mode == MODE_MOCK:
            return None
        if self._config.mode == MODE_EXTERNAL:
            return self._check_external()
        return self._start_managed()

    def _check_external(self) -> HealthStatus:
        status = self._probe(self.base_url)
        if status.is_local_api:
            return status
        if status.health_missing:
            raise LocalApiUnavailableError(
                f"{self.base_url} に GET /health がありません（HTTP 404）。"
                f"手動起動したローカルAPIの場合は、{HEALTH_MISSING_HINT}"
            )
        if status.timed_out:
            raise LocalApiUnavailableError(
                f"手動起動のローカルAPI（{self.base_url}）の /health が {PROBE_TIMEOUT:g} 秒以内に応答しません。"
                f"{HEALTH_TIMEOUT_HINT}"
            )
        if status.reachable:
            raise LocalApiUnavailableError(
                f"{self.base_url} で応答したのはローカルAPIではありません（{status.detail}）。"
                "接続を中止しました。ポート番号を確認してください。"
            )
        raise LocalApiUnavailableError(
            f"手動起動のローカルAPI（{self.base_url}）に接続できません。"
            "ローカルAPIを起動してから「再接続」を押してください。"
        )

    def _start_managed(self) -> HealthStatus:
        with self._lock:
            if self._stopped:
                raise LocalApiError("終了処理中のためローカルAPIを起動しません。")
            process = self._process
            if process is None or process.poll() is not None:
                self._process = None
                self._ensure_port_free()
                if not self.is_implemented():
                    raise LocalApiNotImplementedError(
                        f"ローカルAPI本体（{self._app_dir / 'local_api' / 'main.py'} の app）が未実装のため起動できません。"
                        "手動起動のAPIを使う場合は RECEIPT_LOCAL_API_MODE=external、"
                        "画面だけ確認する場合は USE_MOCK=true を設定してください。"
                    )
                process = self._spawn()
                self._process = process
        return self._wait_until_healthy(process)

    def _ensure_port_free(self) -> None:
        host, port = self._config.host, self._config.port
        status = self._probe(self.base_url)
        if status.is_local_api:
            raise LocalApiPortInUseError(
                f"ポート {port} で別のローカルAPIが既に動いています（この画面が起動したものではありません）。"
                "そのAPIを使う場合は RECEIPT_LOCAL_API_MODE=external を設定し、"
                "使わない場合は停止するかポート番号（RECEIPT_LOCAL_PORT）を変えてください。"
            )
        if status.reachable or self._port_in_use(host, port):
            raise LocalApiPortInUseError(
                f"ポート {port} は別のプログラムが使用中のため、ローカルAPIを起動できません。"
                "ポート番号（RECEIPT_LOCAL_PORT）を変えてください。"
            )

    def _spawn(self) -> subprocess.Popen:
        log_path = self.log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        command = self.command()
        env = dict(os.environ if self._env is None else self._env)
        env.setdefault("PYTHONUNBUFFERED", "1")
        with open(log_path, "ab") as log:
            self._log_offset = log.tell()
            header = f"\n=== {datetime.now().isoformat(timespec='seconds')} start: {' '.join(command)}\n"
            log.write(header.encode("utf-8"))
            log.flush()
            try:
                return self._popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=env,
                    cwd=str(self._app_dir),
                )
            except OSError as exc:
                raise LocalApiStartupError(f"ローカルAPIのプロセスを起動できません: {exc}") from exc

    def _wait_until_healthy(self, process: subprocess.Popen) -> HealthStatus:
        deadline = self._clock() + self._startup_timeout
        last = HealthStatus(reachable=False, detail="未応答")
        while True:
            if self._stopped:
                raise LocalApiError("終了処理中のためローカルAPIの起動を中止しました。")
            code = process.poll()
            if code is not None:
                self._forget(process)
                raise LocalApiStartupError(
                    f"ローカルAPIが起動直後に終了しました（終了コード {code}）。{self._log_hint()}"
                )
            last = self._probe(self.base_url)
            if last.is_local_api:
                if process.poll() is None:
                    return last
                continue
            if last.reachable and last.service not in (None, LOCAL_API_SERVICE_NAME):
                self._discard(process)
                raise LocalApiStartupError(
                    f"起動したプロセスの /health がローカルAPIの識別と一致しません（{last.detail}）。"
                )
            if last.health_missing:
                # 起動済みのアプリが 404 を返している。待っても変わらないのですぐ止める
                self._discard(process)
                raise LocalApiNotImplementedError(
                    f"起動したローカルAPIに GET /health がありません（HTTP 404）。{HEALTH_MISSING_HINT}"
                )
            if self._clock() >= deadline:
                self._discard(process)
                hint = HEALTH_TIMEOUT_HINT if last.timed_out else ""
                raise LocalApiStartupError(
                    f"ローカルAPIが {self._startup_timeout:g} 秒以内に /health へ応答しませんでした"
                    f"（最後の結果: {last.detail}）。{hint}{self._log_hint()}"
                )
            self._sleep(self._poll_interval)

    # ------------------------------------------------------------------
    # 停止
    # ------------------------------------------------------------------

    def stop(self, timeout: float = STOP_TIMEOUT) -> bool:
        """自分が起動した子プロセスだけを停止する（以後は起動しない）。停止した場合 True。"""
        with self._lock:
            self._stopped = True
            process, self._process = self._process, None
        if process is None:
            return False
        _terminate(process, timeout)
        return True

    def _forget(self, process: subprocess.Popen) -> None:
        with self._lock:
            if self._process is process:
                self._process = None

    def _discard(self, process: subprocess.Popen) -> None:
        self._forget(process)
        _terminate(process, STOP_TIMEOUT)

    def _log_hint(self) -> str:
        try:
            with open(self.log_path, "rb") as log:
                log.seek(self._log_offset)
                text = log.read().decode("utf-8", errors="replace").strip()
        except OSError:
            return f"ログ: {self.log_path}"
        tail = text[-_LOG_TAIL_CHARS:]
        return f"ログ: {self.log_path}\n{tail}" if tail else f"ログ: {self.log_path}"


def _terminate(process: subprocess.Popen, timeout: float) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout)


def create_local_api(config: ConnectionConfig) -> LocalApiManager | None:
    """モック以外の接続モードで使うマネージャーを作る（起動はまだしない）。"""
    return None if config.mode == MODE_MOCK else LocalApiManager(config)
