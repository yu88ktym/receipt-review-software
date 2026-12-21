"""GUI 側のローカルAPI子プロセス管理のテスト。

ローカルAPI本体の代わりに ``tests/doubles/health_server.py``（/health だけを返すダブル）を使う。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.api.client import ApiClient
from app.api.mocks import MockApiClient
from app.runtime.local_api import (
    LocalApiError,
    LocalApiManager,
    LocalApiNotImplementedError,
    LocalApiPortInUseError,
    LocalApiStartupError,
    LocalApiUnavailableError,
    create_local_api,
    probe_health,
)
from app.shared.config.connection import (
    MODE_EXTERNAL,
    MODE_MANAGED,
    MODE_MOCK,
    ConnectionConfig,
    load_connection_config,
)
from app.shared.config.settings_io import load_settings
from app.shared.ui.tasks import ImmediateTaskRunner, TaskRunner
from tests.doubles import health_server
from tests.doubles.health_server import HealthServer

DOUBLE = Path(health_server.__file__)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _RecordingPopen:
    """起動した子プロセスを記録する（テスト後の後始末と停止確認用）。"""

    def __init__(self) -> None:
        self.processes: list[subprocess.Popen] = []

    def __call__(self, *args, **kwargs) -> subprocess.Popen:
        process = subprocess.Popen(*args, **kwargs)
        self.processes.append(process)
        return process

    def cleanup(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                process.kill()
                process.wait(5)


@pytest.fixture
def popen():
    recorder = _RecordingPopen()
    yield recorder
    recorder.cleanup()


def _never_spawn(*_args, **_kwargs):
    raise AssertionError("子プロセスを起動してはいけない")


def _manager(port: int, tmp_path: Path, *args: str, mode: str = MODE_MANAGED, **kwargs) -> LocalApiManager:
    kwargs.setdefault("log_path", tmp_path / "local_api.log")
    kwargs.setdefault("startup_timeout", 10.0)
    kwargs.setdefault("poll_interval", 0.05)
    return LocalApiManager(
        ConnectionConfig(mode=mode, port=port),
        command=[sys.executable, str(DOUBLE), "--port", str(port), *args],
        **kwargs,
    )


# -----------------------------------------------------------------------
# managed: 起動・識別・停止
# -----------------------------------------------------------------------

def test_managed_starts_child_checks_health_and_stops_only_it(tmp_path: Path, popen) -> None:
    port = _free_port()
    manager = _manager(port, tmp_path, popen=popen)

    status = manager.ensure_running()

    assert status.is_local_api
    assert manager.owns_running_process
    assert ApiClient(manager.base_url).get_health() == {"ok": True, "service": "receipt-local-api"}
    assert manager.ensure_running().is_local_api  # 起動済みなら再起動しない
    assert len(popen.processes) == 1

    assert manager.stop() is True
    assert popen.processes[0].poll() is not None
    assert not probe_health(manager.base_url).reachable
    assert manager.stop() is False
    with pytest.raises(LocalApiError):
        manager.ensure_running()  # 終了処理後は起動しない
    assert len(popen.processes) == 1


def test_not_implemented_is_reported_without_spawning(tmp_path: Path) -> None:
    manager = LocalApiManager(
        ConnectionConfig(port=_free_port()), app_dir=tmp_path, popen=_never_spawn, log_path=tmp_path / "l.log",
    )
    assert not manager.is_implemented()
    with pytest.raises(LocalApiNotImplementedError, match="未実装"):
        manager.ensure_running()

    (tmp_path / "local_api").mkdir()
    (tmp_path / "local_api" / "main.py").write_text("app = None\n", encoding="utf-8")
    assert manager.is_implemented()
    assert manager.command()[1:4] == ["-m", "uvicorn", "local_api.main:app"]
    assert manager.command()[-4:] == ["--host", "127.0.0.1", "--port", str(manager.config.port)]


@pytest.mark.parametrize("service", ["receipt-local-api", "someone-else", None])
def test_managed_refuses_port_already_in_use(tmp_path: Path, service: str | None) -> None:
    with HealthServer(service=service) as existing:
        manager = _manager(existing.port, tmp_path, popen=_never_spawn)
        with pytest.raises(LocalApiPortInUseError, match=str(existing.port)):
            manager.ensure_running()
        # 停止対象は自分が起動したものだけ
        assert manager.stop() is False
        assert probe_health(f"http://127.0.0.1:{existing.port}").reachable


def test_managed_refuses_non_http_listener(tmp_path: Path) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        manager = _manager(
            port, tmp_path, popen=_never_spawn, probe=lambda url: probe_health(url, timeout=0.2),
        )
        with pytest.raises(LocalApiPortInUseError):
            manager.ensure_running()


def test_child_exit_is_reported_with_log(tmp_path: Path, popen) -> None:
    manager = _manager(_free_port(), tmp_path, "--exit-code", "3", popen=popen)
    with pytest.raises(LocalApiStartupError) as excinfo:
        manager.ensure_running()
    message = str(excinfo.value)
    assert "終了コード 3" in message
    assert "double: exiting with 3" in message
    assert not manager.owns_running_process


@pytest.mark.parametrize(
    ("args", "expected"),
    [(("--service", "other-service"), "識別"), (("--not-ok",), "応答しませんでした")],
)
def test_unhealthy_child_is_stopped(tmp_path: Path, popen, args: tuple[str, ...], expected: str) -> None:
    manager = _manager(_free_port(), tmp_path, *args, popen=popen, startup_timeout=1.0)
    with pytest.raises(LocalApiStartupError, match=expected):
        manager.ensure_running()
    assert popen.processes[0].poll() is not None
    assert not manager.owns_running_process


def test_child_without_health_route_is_reported_as_not_implemented_without_waiting(tmp_path: Path, popen) -> None:
    manager = _manager(_free_port(), tmp_path, "--no-health", popen=popen, startup_timeout=30.0)
    started = time.monotonic()
    with pytest.raises(LocalApiNotImplementedError, match="GET /health がありません"):
        manager.ensure_running()
    assert time.monotonic() - started < 10
    assert popen.processes[0].poll() is not None
    assert not manager.owns_running_process


def test_health_that_waits_for_cloud_is_stopped_with_hint(tmp_path: Path, popen) -> None:
    manager = _manager(_free_port(), tmp_path, "--health-delay", "30", popen=popen, startup_timeout=3.0)
    with pytest.raises(LocalApiStartupError, match="/health はクラウドへの接続を待たずにすぐ返してください"):
        manager.ensure_running()
    assert popen.processes[0].poll() is not None
    assert not manager.owns_running_process


@pytest.mark.skipif(os.name != "posix", reason="SIGTERM を無視するダブルは POSIX のみ")
def test_stop_kills_child_that_ignores_terminate(tmp_path: Path, popen) -> None:
    manager = _manager(_free_port(), tmp_path, "--ignore-term", popen=popen)
    manager.ensure_running()
    started = time.monotonic()
    assert manager.stop(timeout=0.5) is True
    assert popen.processes[0].poll() is not None
    assert time.monotonic() - started < 5


def test_stop_during_startup_aborts_and_stops_child(tmp_path: Path, popen) -> None:
    manager = _manager(_free_port(), tmp_path, "--not-ok", popen=popen, startup_timeout=30.0)
    errors: list[BaseException] = []

    def run() -> None:
        try:
            manager.ensure_running()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    deadline = time.monotonic() + 5
    while not popen.processes and time.monotonic() < deadline:
        time.sleep(0.01)
    assert manager.stop() is True
    worker.join(10)

    assert not worker.is_alive()
    assert isinstance(errors[0], LocalApiError)
    assert popen.processes[0].poll() is not None


# -----------------------------------------------------------------------
# external / mock
# -----------------------------------------------------------------------

def test_external_connects_only_to_matching_service_and_never_stops_it(tmp_path: Path) -> None:
    with HealthServer() as existing:
        manager = _manager(existing.port, tmp_path, mode=MODE_EXTERNAL, popen=_never_spawn)
        assert manager.ensure_running().is_local_api
        assert manager.stop() is False
        assert probe_health(manager.base_url).is_local_api

    with HealthServer(service="other") as other:
        manager = _manager(other.port, tmp_path, mode=MODE_EXTERNAL, popen=_never_spawn)
        with pytest.raises(LocalApiUnavailableError, match="ローカルAPIではありません"):
            manager.ensure_running()

    with HealthServer(health=False) as without_health:
        manager = _manager(without_health.port, tmp_path, mode=MODE_EXTERNAL, popen=_never_spawn)
        with pytest.raises(LocalApiUnavailableError, match="GET /health がありません"):
            manager.ensure_running()

    with HealthServer(delay=3) as slow:
        manager = _manager(slow.port, tmp_path, mode=MODE_EXTERNAL, popen=_never_spawn)
        with pytest.raises(LocalApiUnavailableError, match="応答しません。/health はクラウドへの接続を待たず"):
            manager.ensure_running()

    manager = _manager(_free_port(), tmp_path, mode=MODE_EXTERNAL, popen=_never_spawn)
    with pytest.raises(LocalApiUnavailableError, match="接続できません"):
        manager.ensure_running()


def test_mock_mode_has_no_local_api_process() -> None:
    assert create_local_api(ConnectionConfig(mode=MODE_MOCK)) is None
    assert isinstance(create_local_api(ConnectionConfig()), LocalApiManager)


def test_local_api_traffic_ignores_proxy_environment(monkeypatch) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as closed:
        closed.bind(("127.0.0.1", 0))
        proxy = f"http://127.0.0.1:{closed.getsockname()[1]}"
    monkeypatch.setenv("HTTP_PROXY", proxy)
    monkeypatch.setenv("http_proxy", proxy)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    with HealthServer() as server:
        base = f"http://127.0.0.1:{server.port}"
        assert probe_health(base).is_local_api
        assert ApiClient(base).get_health()["service"] == "receipt-local-api"


def test_settings_screen_port_and_mode_feed_connection_config(qapp) -> None:
    from app.features.settings.settings_tab import TabSettings

    tab = TabSettings()
    tab.local_api_mode_combo.setCurrentIndex(tab.local_api_mode_combo.findData(MODE_EXTERNAL))
    tab.local_api_port_spin.setValue(18765)
    tab.save_btn.click()

    config = load_connection_config({}, load_settings())
    assert (config.mode, config.base_url) == (MODE_EXTERNAL, "http://127.0.0.1:18765")
    reloaded = TabSettings()
    assert reloaded.local_api_port_spin.value() == 18765
    assert reloaded.local_api_mode_combo.currentData() == MODE_EXTERNAL


# -----------------------------------------------------------------------
# MainWindow との連携
# -----------------------------------------------------------------------

class _FakeLocalApi:
    base_url = "http://127.0.0.1:8001"

    def __init__(self, *, error: BaseException | None = None, gate: threading.Event | None = None) -> None:
        self.error = error
        self.gate = gate
        self.calls = 0
        self.stops = 0

    def ensure_running(self):
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(5)
        if self.error is not None:
            raise self.error

    def stop(self) -> bool:
        self.stops += 1
        return False


def test_main_window_loads_only_after_local_api_is_ready_and_can_reconnect(qapp) -> None:
    from app.entrypoints.main_window import MainWindow

    client = MockApiClient()
    local_api = _FakeLocalApi(error=LocalApiNotImplementedError("ローカルAPI本体（src/local_api/main.py の app）が未実装"))
    window = MainWindow(api_client=client, runner=ImmediateTaskRunner(), local_api=local_api)
    try:
        window.start()
        # 失敗時はモック・クラウドへ切り替えず、データも読まない
        assert client.list_calls == []
        assert "未実装" in window.connection_label.text()
        assert window._tab_list.page_label.text() == "未取得"  # 0件と表示しない
        assert window._tab_quality.page_label.text() == "未取得"
        assert not window.reconnect_btn.isHidden() and window.reconnect_btn.isEnabled()

        local_api.error = None
        window.reconnect_btn.click()
        assert local_api.calls == 2
        assert client.list_calls
        assert "接続しました" in window.connection_label.text()
        assert "全 6 件" in window._tab_list.page_label.text()
        assert window.reconnect_btn.isHidden()
    finally:
        window.shutdown()
        window.shutdown()
        window.deleteLater()
    assert local_api.stops == 1


def test_main_window_does_not_block_gui_thread_while_starting(qapp) -> None:
    from app.entrypoints.main_window import MainWindow

    client = MockApiClient()
    gate = threading.Event()
    local_api = _FakeLocalApi(gate=gate)
    runner = TaskRunner()
    window = MainWindow(api_client=client, runner=runner, local_api=local_api)
    try:
        started = time.monotonic()
        window.start()
        assert time.monotonic() - started < 1
        assert "準備しています" in window.connection_label.text()
        assert runner.active_labels() == ["ローカルAPIの起動"]
        assert client.list_calls == []

        gate.set()
        deadline = time.monotonic() + 5
        while not client.list_calls:
            assert time.monotonic() < deadline
            qapp.processEvents()
            time.sleep(0.005)
    finally:
        gate.set()
        window.shutdown()
        window.deleteLater()
    assert local_api.stops == 1


def test_closing_while_starting_aborts_startup_without_waiting(qapp, tmp_path: Path, popen) -> None:
    from app.entrypoints.main_window import MainWindow

    # 起動しても /health が ok にならないダブル（起動待ちが続く）
    port = _free_port()
    local_api = _manager(port, tmp_path, "--not-ok", popen=popen, startup_timeout=30.0)
    client = MockApiClient()
    window = MainWindow(api_client=client, runner=TaskRunner(), local_api=local_api)
    window.start()
    deadline = time.monotonic() + 5
    while not popen.processes and time.monotonic() < deadline:
        time.sleep(0.01)

    started = time.monotonic()
    window.shutdown()
    window.deleteLater()

    assert time.monotonic() - started < 5
    assert popen.processes[0].poll() is not None
    assert client.list_calls == []
