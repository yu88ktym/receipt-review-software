"""店名・支払方法の自動補完候補の保存と候補連携。PySide6 に依存しない。

保存形式は Streamlit 版の ``autocomplete.json`` と同じ::

    {"store_name": {"表記ゆれ": "正規化後", ...}, "payment_method": {...}}

候補は正規化後の値の重複なし一覧。確定・修正で新しい値が使われると ``{値: 値}`` を追加する。
"""
from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from pathlib import Path

from app.shared.config.paths import AUTOCOMPLETE_FILENAME, user_data_dir
from app.shared.config.settings_io import write_json_atomic

STORE_NAME = "store_name"
PAYMENT_METHOD = "payment_method"
FIELDS = (STORE_NAME, PAYMENT_METHOD)


class AutocompleteFormatError(ValueError):
    """自動補完ファイルの形式が想定と異なる。"""


def parse_autocomplete(data: object) -> dict[str, dict[str, str]]:
    """JSON の内容を検証し、``{field: {variant: normalized}}`` へ整える。"""
    if not isinstance(data, Mapping):
        raise AutocompleteFormatError("自動補完データはオブジェクト形式である必要があります。")
    result: dict[str, dict[str, str]] = {}
    for field in FIELDS:
        raw = data.get(field) or {}
        if not isinstance(raw, Mapping):
            raise AutocompleteFormatError(f"{field} は「表記ゆれ: 正規化後」の形式である必要があります。")
        mapping: dict[str, str] = {}
        for variant, normalized in raw.items():
            v = str(variant).strip()
            n = str(normalized).strip() if normalized is not None else ""
            if v and n:
                mapping[v] = n
        result[field] = mapping
    return result


def read_autocomplete_file(path: Path) -> dict[str, dict[str, str]]:
    return parse_autocomplete(json.loads(path.read_text(encoding="utf-8")))


class AutocompleteStore:
    """自動補完の対応表を JSON ファイルに保存する。複数スレッドから呼ばれてもよい。"""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._data: dict[str, dict[str, str]] | None = None

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else user_data_dir() / AUTOCOMPLETE_FILENAME

    # ------------------------------------------------------------------
    # 読み取り
    # ------------------------------------------------------------------

    def mappings(self, field: str) -> dict[str, str]:
        _check_field(field)
        with self._lock:
            return dict(self._loaded()[field])

    def candidates(self, field: str) -> list[str]:
        """正規化後の値を重複なし・昇順で返す。"""
        _check_field(field)
        with self._lock:
            return sorted(set(self._loaded()[field].values()))

    def store_names(self) -> list[str]:
        return self.candidates(STORE_NAME)

    def payment_methods(self) -> list[str]:
        return self.candidates(PAYMENT_METHOD)

    def normalize(self, field: str, value: str | None) -> str | None:
        """表記ゆれを正規化後の値へ置き換える。未登録ならそのまま返す。"""
        _check_field(field)
        if value is None:
            return None
        text = value.strip()
        with self._lock:
            return self._loaded()[field].get(text, text)

    # ------------------------------------------------------------------
    # 更新
    # ------------------------------------------------------------------

    def remember(self, *, store_name: str | None = None, payment_method: str | None = None) -> None:
        """確定・修正で使われた値が候補になければ追加する。"""
        with self._lock:
            data = self._copy()
            changed = False
            for field, value in ((STORE_NAME, store_name), (PAYMENT_METHOD, payment_method)):
                text = (value or "").strip()
                if not text:
                    continue
                mapping = data[field]
                if text in mapping or text in mapping.values():
                    continue
                mapping[text] = text
                changed = True
            if changed:
                self._commit(data)

    def add_mapping(self, field: str, variant: str, normalized: str) -> None:
        _check_field(field)
        v, n = variant.strip(), normalized.strip()
        if not v or not n:
            raise ValueError("表記ゆれと正規化後の値を両方入力してください。")
        with self._lock:
            data = self._copy()
            data[field][v] = n
            self._commit(data)

    def remove_mapping(self, field: str, variant: str) -> bool:
        _check_field(field)
        with self._lock:
            data = self._copy()
            if variant not in data[field]:
                return False
            del data[field][variant]
            self._commit(data)
            return True

    def merge(self, other: Mapping[str, Mapping[str, str]]) -> int:
        """他の対応表を取り込む。既にある表記ゆれは上書きしない。追加件数を返す。"""
        incoming = parse_autocomplete(other)
        with self._lock:
            data = self._copy()
            added = 0
            for field in FIELDS:
                for variant, normalized in incoming[field].items():
                    if variant not in data[field]:
                        data[field][variant] = normalized
                        added += 1
            if added:
                self._commit(data)
            return added

    def reload(self) -> None:
        with self._lock:
            self._data = None

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _loaded(self) -> dict[str, dict[str, str]]:
        if self._data is None:
            path = self.path
            if path.exists():
                self._data = read_autocomplete_file(path)
            else:
                self._data = {field: {} for field in FIELDS}
        return self._data

    def _copy(self) -> dict[str, dict[str, str]]:
        return {field: dict(mapping) for field, mapping in self._loaded().items()}

    def _commit(self, data: dict[str, dict[str, str]]) -> None:
        """保存に成功したときだけメモリ上の内容を置き換える。"""
        write_json_atomic(self.path, data)
        self._data = data


def _check_field(field: str) -> None:
    if field not in FIELDS:
        raise ValueError(f"未知の項目です: {field!r}")
