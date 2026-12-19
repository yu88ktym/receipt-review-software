"""旧データ（GUI 旧設定・Streamlit 版の設定／自動補完／送信履歴）の移行。PySide6 に依存しない。

手順:

1. 移行元と現在の保存データを ``<保存先>/backup/<日時>/`` へ複製する（SQLite はバックアップ API で
   読み取り専用のまま一貫した複製を作る）。
2. 複製から利用者データ領域へ取り込む。既存の値・履歴は上書きしない。

移行元のファイルは読み取りのみで、変更・削除しない（Streamlit 版が起動中でもよい）。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from app.features.autocomplete.store import AutocompleteStore, read_autocomplete_file
from app.features.ingest.history import UploadHistory
from app.shared.config import settings_io
from app.shared.config.paths import (
    AUTOCOMPLETE_FILENAME,
    BACKUP_DIRNAME,
    SETTINGS_FILENAME,
    UPLOAD_HISTORY_FILENAME,
    user_data_dir,
)

CONSOLE_DIR_ENV = "RECEIPT_REVIEW_CONSOLE_DIR"
CONSOLE_DIR_NAME = "receipt_review_console"

# Streamlit 版 settings.json のうち、GUI に対応する項目だけを移す（GUI のキー, Streamlit のパス, 最小, 最大）
_CONSOLE_SETTING_MAP: tuple[tuple[str, tuple[str, str], int, int], ...] = (
    ("page_size", ("ui", "initial_page_size"), 1, 500),
    ("detail_panel_width_percent", ("ui", "right_panel_width_pct"), 10, 50),
    ("diff_page_size", ("sync", "changes_page_size"), 1, 500),
    ("auto_interval", ("sync", "auto_interval_sec"), 0, 3600),
)


@dataclass(frozen=True)
class MigrationSources:
    legacy_settings: Path | None = None
    console_dir: Path | None = None

    @property
    def console_settings(self) -> Path | None:
        return self.console_dir / "app" / SETTINGS_FILENAME if self.console_dir else None

    @property
    def console_autocomplete(self) -> Path | None:
        return self.console_dir / "app" / AUTOCOMPLETE_FILENAME if self.console_dir else None

    @property
    def console_upload_log(self) -> Path | None:
        return self.console_dir / "data" / "upload_log.db" if self.console_dir else None


def default_sources(environ: Mapping[str, str] | None = None) -> MigrationSources:
    """移行元の候補。Streamlit 版の場所は環境変数か、リポジトリと同じ階層から探す。"""
    env = os.environ if environ is None else environ
    console: Path | None = None
    configured = (env.get(CONSOLE_DIR_ENV) or "").strip()
    if configured:
        console = Path(configured).expanduser()
    else:
        sibling = settings_io.LEGACY_SETTINGS_PATH.parent.parent / CONSOLE_DIR_NAME
        if sibling.is_dir():
            console = sibling
    legacy = settings_io.LEGACY_SETTINGS_PATH
    return MigrationSources(legacy_settings=legacy if legacy.is_file() else None, console_dir=console)


@dataclass
class MigrationStep:
    name: str
    message: str
    ok: bool = True


@dataclass
class MigrationReport:
    backup_dir: Path | None = None
    steps: list[MigrationStep] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(step.ok for step in self.steps)

    @property
    def migrated_anything(self) -> bool:
        return any(step.ok and step.message.startswith("取り込み") for step in self.steps)

    def summary(self) -> str:
        lines = [f"{'✔' if s.ok else '✖'} {s.name}: {s.message}" for s in self.steps]
        if self.backup_dir is not None:
            lines.append(f"バックアップ: {self.backup_dir}")
        return "\n".join(lines)


class LegacyDataMigrator:
    def __init__(
        self,
        autocomplete: AutocompleteStore,
        history: UploadHistory,
        *,
        data_dir: Callable[[], Path] = user_data_dir,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._autocomplete = autocomplete
        self._history = history
        self._data_dir = data_dir
        self._clock = clock

    def migrate(self, sources: MigrationSources) -> MigrationReport:
        report = MigrationReport()
        legacy_settings = _existing(sources.legacy_settings)
        console_settings = _existing(sources.console_settings)
        console_autocomplete = _existing(sources.console_autocomplete)
        console_upload_log = _existing(sources.console_upload_log)
        if not any((legacy_settings, console_settings, console_autocomplete, console_upload_log)):
            report.steps.append(MigrationStep("移行元", "移行できるデータが見つかりません。", ok=False))
            return report

        try:
            backup_dir = self._make_backup_dir()
            copies = self._backup(
                backup_dir,
                {
                    "gui_settings.json": legacy_settings,
                    "console/app/settings.json": console_settings,
                    "console/app/autocomplete.json": console_autocomplete,
                    "console/data/upload_log.db": console_upload_log,
                },
            )
        except (OSError, sqlite3.Error) as exc:
            # バックアップできない場合は何も取り込まない
            report.steps.append(MigrationStep("バックアップ", f"失敗したため移行を中止しました。{exc}", ok=False))
            return report
        report.backup_dir = backup_dir

        self._step(report, "設定", lambda: self._import_settings(
            copies.get("gui_settings.json"), copies.get("console/app/settings.json")))
        self._step(report, "自動補完", lambda: self._import_autocomplete(copies.get("console/app/autocomplete.json")))
        self._step(report, "送信履歴", lambda: self._import_history(copies.get("console/data/upload_log.db")))
        return report

    # ------------------------------------------------------------------
    # バックアップ
    # ------------------------------------------------------------------

    def _make_backup_dir(self) -> Path:
        root = self._data_dir() / BACKUP_DIRNAME
        stamp = self._clock().strftime("%Y%m%d-%H%M%S")
        for suffix in ("", *(f"-{n}" for n in range(1, 100))):
            candidate = root / f"{stamp}{suffix}"
            try:
                candidate.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                continue
            return candidate
        raise OSError(f"バックアップ先を作成できません: {root}")

    def _backup(self, backup_dir: Path, sources: Mapping[str, Path | None]) -> dict[str, Path]:
        """移行元と、取り込み前の現在データを複製する。"""
        current = {
            f"current/{SETTINGS_FILENAME}": settings_io.settings_path(),
            f"current/{AUTOCOMPLETE_FILENAME}": self._autocomplete.path,
            f"current/{UPLOAD_HISTORY_FILENAME}": self._history.path,
        }
        copies: dict[str, Path] = {}
        for name, source in (*sources.items(), *current.items()):
            if source is None or not source.is_file():
                continue
            target = backup_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.suffix == ".db":
                _backup_sqlite(source, target)
            else:
                shutil.copy2(source, target)
            copies[name] = target
        return copies

    # ------------------------------------------------------------------
    # 取り込み
    # ------------------------------------------------------------------

    @staticmethod
    def _step(report: MigrationReport, name: str, action: Callable[[], str | None]) -> None:
        try:
            message = action()
        except (OSError, ValueError, sqlite3.Error) as exc:
            report.steps.append(MigrationStep(name, f"失敗しました。{exc}", ok=False))
            return
        if message is not None:
            report.steps.append(MigrationStep(name, message))

    @staticmethod
    def _import_settings(gui_copy: Path | None, console_copy: Path | None) -> str | None:
        if gui_copy is None and console_copy is None:
            return None
        current = settings_io.load_settings()
        merged = dict(current)
        if gui_copy is not None:
            legacy = json.loads(gui_copy.read_text(encoding="utf-8"))
            if not isinstance(legacy, dict):
                raise ValueError("旧設定ファイルの形式が想定と異なります。")
            for key, value in legacy.items():
                merged.setdefault(key, value)
        if console_copy is not None:
            for key, value in console_settings_to_gui(json.loads(console_copy.read_text(encoding="utf-8"))).items():
                merged.setdefault(key, value)
        added = len(merged) - len(current)
        if added:
            settings_io.save_settings(merged)
        return f"取り込み {added} 項目（既存の設定は変更していません）"

    def _import_autocomplete(self, copy: Path | None) -> str | None:
        if copy is None:
            return None
        added = self._autocomplete.merge(read_autocomplete_file(copy))
        return f"取り込み {added} 件（既存の表記ゆれは上書きしていません）"

    def _import_history(self, copy: Path | None) -> str | None:
        if copy is None:
            return None
        added = self._history.import_from(copy)
        return f"取り込み {added} 件（同じ受付IDの履歴は上書きしていません）"


def console_settings_to_gui(data: object) -> dict[str, int]:
    """Streamlit 版 settings.json から GUI で使える項目だけを取り出す（範囲外は捨てる）。"""
    if not isinstance(data, Mapping):
        raise ValueError("Streamlit 版設定ファイルの形式が想定と異なります。")
    result: dict[str, int] = {}
    for key, (section, name), low, high in _CONSOLE_SETTING_MAP:
        group = data.get(section)
        value = group.get(name) if isinstance(group, Mapping) else None
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        number = int(value)
        if low <= number <= high:
            result[key] = number
    return result


def _existing(path: Path | None) -> Path | None:
    return path if path is not None and path.is_file() else None


def _backup_sqlite(source: Path, target: Path) -> None:
    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as src, \
            closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
