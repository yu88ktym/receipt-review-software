"""利用者ごとの永続データ（設定・自動補完・アップロード履歴）の保存先。PySide6 に依存しない。

実行ファイルやリポジトリと同じ場所には保存せず、OS の利用者データ領域を使う。

- Linux: ``$XDG_DATA_HOME/receipt-review-software``（既定 ``~/.local/share/...``）
- Windows: ``%APPDATA%\\receipt-review-software``
- macOS: ``~/Library/Application Support/receipt-review-software``

環境変数 ``RECEIPT_REVIEW_DATA_DIR`` で保存先を明示的に変更できる（テストもこれを使う）。
"""
from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

APP_DIR_NAME = "receipt-review-software"
DATA_DIR_ENV = "RECEIPT_REVIEW_DATA_DIR"

SETTINGS_FILENAME = "settings.json"
AUTOCOMPLETE_FILENAME = "autocomplete.json"
UPLOAD_HISTORY_FILENAME = "upload_history.db"
BACKUP_DIRNAME = "backup"


def user_data_dir(
    environ: Mapping[str, str] | None = None,
    *,
    platform: str | None = None,
    home: Path | None = None,
) -> Path:
    """利用者データの保存先ディレクトリを返す（作成はしない）。"""
    env = os.environ if environ is None else environ
    override = (env.get(DATA_DIR_ENV) or "").strip()
    if override:
        return Path(override).expanduser()

    platform = platform or sys.platform
    home = home or Path.home()
    if platform.startswith("win"):
        base = env.get("APPDATA") or str(home / "AppData" / "Roaming")
    elif platform == "darwin":
        base = str(home / "Library" / "Application Support")
    else:
        base = env.get("XDG_DATA_HOME") or str(home / ".local" / "share")
    return Path(base) / APP_DIR_NAME


def data_file(name: str) -> Path:
    """保存先ディレクトリ内のファイルパスを返す（作成はしない）。"""
    return user_data_dir() / name
