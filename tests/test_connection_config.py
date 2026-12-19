from pathlib import Path

import pytest

from app.shared.config.connection import (
    MODE_EXTERNAL,
    MODE_MANAGED,
    MODE_MOCK,
    load_connection_config,
    read_gui_env,
)


def test_default_is_managed_local_api_on_8001() -> None:
    config = load_connection_config({}, {})
    assert config.mode == MODE_MANAGED
    assert config.base_url == "http://127.0.0.1:8001"
    assert not config.use_mock


def test_use_mock_env_selects_mock() -> None:
    config = load_connection_config({"USE_MOCK": "true", "RECEIPT_LOCAL_API_MODE": "managed"}, {})
    assert config.mode == MODE_MOCK
    assert config.use_mock


def test_env_overrides_settings() -> None:
    config = load_connection_config(
        {"RECEIPT_LOCAL_PORT": "18001", "RECEIPT_LOCAL_API_MODE": "external"},
        {"local_api_port": 9000, "local_api_mode": "managed"},
    )
    assert config.mode == MODE_EXTERNAL
    assert config.base_url == "http://127.0.0.1:18001"


def test_settings_used_when_env_absent() -> None:
    config = load_connection_config({}, {"local_api_port": 9000, "local_api_mode": "external"})
    assert (config.mode, config.port) == (MODE_EXTERNAL, 9000)


@pytest.mark.parametrize("port", ["80", "70000", "abc", "-1"])
def test_invalid_port_is_rejected(port: str) -> None:
    with pytest.raises(ValueError):
        load_connection_config({"RECEIPT_LOCAL_PORT": port}, {})


def test_invalid_mode_is_rejected() -> None:
    with pytest.raises(ValueError):
        load_connection_config({"RECEIPT_LOCAL_API_MODE": "cloud"}, {})


def test_env_file_cloud_keys_are_ignored(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "API_BASE_URL=https://cloud.example\nAPI_KEY=secret\nRECEIPT_LOCAL_PORT=18002\n",
        encoding="utf-8",
    )
    values = read_gui_env(environ={"RECEIPT_LOCAL_API_MODE": "external"}, env_file=env_file)
    assert values == {"RECEIPT_LOCAL_PORT": "18002", "RECEIPT_LOCAL_API_MODE": "external"}
