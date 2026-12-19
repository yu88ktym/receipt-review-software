"""設定の永続化（読み込み・書き込み）。PySide6 に依存しない。

保存先は利用者ごとのデータ領域（:mod:`app.shared.config.paths`）。
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from app.shared.config.paths import SETTINGS_FILENAME, user_data_dir

# 保存先を固定したい場合（テストなど）だけ設定する。None なら利用者データ領域を使う。
_SETTINGS_PATH: Path | None = None

# 旧バージョンがリポジトリ直下に保存していた settings.json（移行元。読み取りのみ）
LEGACY_SETTINGS_PATH = Path(__file__).resolve().parents[4] / SETTINGS_FILENAME


def settings_path() -> Path:
    return _SETTINGS_PATH if _SETTINGS_PATH is not None else user_data_dir() / SETTINGS_FILENAME


def load_settings() -> dict:
    """settings.json を読み込んで辞書を返す。ファイルがなければ空の辞書を返す。"""
    path = settings_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        return data if isinstance(data, dict) else {}
    return {}


def save_settings(data: dict) -> None:
    """設定を settings.json に書き込む（途中で失敗しても既存ファイルを壊さない）。"""
    write_json_atomic(settings_path(), data)


def write_json_atomic(path: Path, data: object) -> None:
    """一時ファイルへ書いてから置き換える。保存先ディレクトリがなければ作る。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
