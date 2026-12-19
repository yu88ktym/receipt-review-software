"""アップロード送信履歴（受付番号・送信結果・再送状況）の保存。PySide6 に依存しない。

テーブル構成は Streamlit 版の ``data/upload_log.db`` と互換（``filename`` と ``error`` 列を追加）。
GUI は送信の記録と表示だけを行い、再送の実行はしない（``next_retry_at`` / ``retry_count`` は表示のみ）。
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from app.shared.config.paths import UPLOAD_HISTORY_FILENAME, user_data_dir

STATUS_SENDING = "送信中"
STATUS_SUCCESS = "成功"
STATUS_DEDUP = "成功（完全重複）"
STATUS_FAILED = "失敗"
STATUS_RETRY_PENDING = "再送準備中"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS upload_log (
    x_upload_id   TEXT    PRIMARY KEY,
    receipt_no    INTEGER NOT NULL,
    sent_at       TEXT    NOT NULL,
    send_status   TEXT    NOT NULL,
    image_id      TEXT,
    success_at    TEXT,
    next_retry_at TEXT,
    retry_count   INTEGER NOT NULL DEFAULT 0,
    image_bytes   BLOB,
    filename      TEXT,
    error         TEXT
);
CREATE TABLE IF NOT EXISTS upload_seq (
    id INTEGER PRIMARY KEY AUTOINCREMENT
);
"""
_ADDED_COLUMNS = {"filename": "TEXT", "error": "TEXT"}
_LEGACY_COLUMNS = (
    "x_upload_id", "receipt_no", "sent_at", "send_status", "image_id",
    "success_at", "next_retry_at", "retry_count", "image_bytes",
)


class OutcomeLike(Protocol):
    upload_id: str
    ok: bool
    image_id: str | None
    dedup_hit: bool
    error: str | None


@dataclass(frozen=True)
class HistoryEntry:
    upload_id: str
    receipt_no: int
    sent_at: str
    send_status: str
    image_id: str | None = None
    success_at: str | None = None
    next_retry_at: str | None = None
    retry_count: int = 0
    filename: str | None = None
    error: str | None = None

    @property
    def is_retry_pending(self) -> bool:
        return self.send_status.startswith(STATUS_RETRY_PENDING)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def outcome_status(outcome: OutcomeLike) -> str:
    if not outcome.ok:
        return STATUS_FAILED
    return STATUS_DEDUP if outcome.dedup_hit else STATUS_SUCCESS


class UploadHistory:
    """操作ごとに接続を開くため、ワーカースレッドから呼んでもよい。"""

    def __init__(self, path: Path | None = None, *, clock=_now) -> None:
        self._path = path
        self._clock = clock

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else user_data_dir() / UPLOAD_HISTORY_FILENAME

    # ------------------------------------------------------------------
    # 送信の記録（IngestService から呼ばれる）
    # ------------------------------------------------------------------

    def record_sending(self, upload_id: str, filename: str) -> int:
        """送信開始を記録し、受付番号を返す。"""
        with self._connect() as conn:
            receipt_no = int(conn.execute("INSERT INTO upload_seq DEFAULT VALUES").lastrowid)
            conn.execute(
                "INSERT INTO upload_log (x_upload_id, receipt_no, sent_at, send_status, filename)"
                " VALUES (?, ?, ?, ?, ?)",
                (upload_id, receipt_no, self._clock(), STATUS_SENDING, filename),
            )
        return receipt_no

    def record_outcome(self, outcome: OutcomeLike) -> None:
        status = outcome_status(outcome)
        with self._connect() as conn:
            conn.execute(
                "UPDATE upload_log SET send_status = ?, image_id = ?, success_at = ?, error = ?"
                " WHERE x_upload_id = ?",
                (
                    status,
                    outcome.image_id,
                    self._clock() if outcome.ok else None,
                    None if outcome.ok else outcome.error,
                    outcome.upload_id,
                ),
            )

    # ------------------------------------------------------------------
    # 表示・移行
    # ------------------------------------------------------------------

    def list_entries(self, limit: int = 500) -> list[HistoryEntry]:
        """受付番号の新しい順に返す（画像本体は読まない）。"""
        if not self.path.exists():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT x_upload_id, receipt_no, sent_at, send_status, image_id, success_at,"
                " next_retry_at, retry_count, filename, error"
                " FROM upload_log ORDER BY receipt_no DESC, sent_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            HistoryEntry(
                upload_id=row[0],
                receipt_no=int(row[1]),
                sent_at=row[2],
                send_status=row[3],
                image_id=row[4],
                success_at=row[5],
                next_retry_at=row[6],
                retry_count=int(row[7] or 0),
                filename=row[8],
                error=row[9],
            )
            for row in rows
        ]

    def import_from(self, source: Path) -> int:
        """Streamlit 版の履歴DBを取り込む。既にある受付ID は上書きしない。追加件数を返す。

        元のDBは読み取り専用で開き、変更しない。
        """
        with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as src:
            columns = {row[1] for row in src.execute("PRAGMA table_info(upload_log)")}
            missing = {"x_upload_id", "receipt_no", "sent_at", "send_status"} - columns
            if missing:
                raise ValueError(f"履歴DBの形式が想定と異なります（不足列: {', '.join(sorted(missing))}）")
            selected = [c for c in (*_LEGACY_COLUMNS, *_ADDED_COLUMNS) if c in columns]
            rows = src.execute(f"SELECT {', '.join(selected)} FROM upload_log").fetchall()

        placeholders = ", ".join("?" for _ in selected)
        added = 0
        with self._connect() as conn:
            for row in rows:
                cur = conn.execute(
                    f"INSERT OR IGNORE INTO upload_log ({', '.join(selected)}) VALUES ({placeholders})",
                    row,
                )
                added += cur.rowcount
            # 取り込んだ受付番号より後の番号から採番する
            max_no = conn.execute("SELECT MAX(receipt_no) FROM upload_log").fetchone()[0]
            current = conn.execute("SELECT MAX(id) FROM upload_seq").fetchone()[0] or 0
            if max_no is not None and int(max_no) > int(current):
                conn.execute("INSERT INTO upload_seq (id) VALUES (?)", (int(max_no),))
        return added

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as conn:
            with conn:
                conn.executescript(_SCHEMA)
                existing = {row[1] for row in conn.execute("PRAGMA table_info(upload_log)")}
                for name, kind in _ADDED_COLUMNS.items():
                    if name not in existing:
                        conn.execute(f"ALTER TABLE upload_log ADD COLUMN {name} {kind}")
            with conn:
                yield conn
