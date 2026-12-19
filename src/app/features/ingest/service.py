"""画像アップロード（取り込み）の手順。PySide6 に依存しない。

ファイルの読み込み・送信可否の判定・``upload_id`` の採番・送信を担当する。
送信先はローカル API クライアントに限定し、再送の実行はここでは行わない。
"""
from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from app.api.errors import describe_api_error
from app.api.upload_media import guess_upload_mime, is_supported_upload
from app.shared.models.types import IngestImageResponse


class IngestClient(Protocol):
    def ingest_image(self, image_bytes: bytes, upload_id: str, filename: str = ...) -> IngestImageResponse: ...


@dataclass(frozen=True)
class UploadOutcome:
    filename: str
    upload_id: str
    ok: bool
    image_id: str | None = None
    dedup_hit: bool = False
    error: str | None = None
    receipt_no: int | None = None
    history_error: str | None = None


class UploadHistoryRecorder(Protocol):
    def record_sending(self, upload_id: str, filename: str) -> int: ...

    def record_outcome(self, outcome: UploadOutcome) -> None: ...


def split_supported(paths: Iterable[str]) -> tuple[list[str], list[str]]:
    """送信できるファイルと、拡張子が対象外のファイルに分ける。"""
    supported: list[str] = []
    rejected: list[str] = []
    for path in paths:
        (supported if is_supported_upload(path) else rejected).append(path)
    return supported, rejected


def summarize(outcomes: list[UploadOutcome], rejected: list[str] | None = None) -> str:
    ok = [o for o in outcomes if o.ok]
    failed = [o for o in outcomes if not o.ok]
    lines = [f"送信完了: 成功 {len(ok)} 件、失敗 {len(failed)} 件"]
    dedup = [o for o in ok if o.dedup_hit]
    if dedup:
        lines.append(f"（うち {len(dedup)} 件は既存画像と同一のため、既存のIDを返しました）")
    if failed:
        lines.append("失敗詳細:")
        lines.extend(f"  - {o.filename}: {o.error}" for o in failed)
    history_errors = [o for o in outcomes if o.history_error]
    if history_errors:
        lines.append(f"送信履歴の記録に失敗しました: {history_errors[0].history_error}")
    if rejected:
        lines.append("対象外の形式のため送信しなかったファイル:")
        lines.extend(f"  - {Path(p).name}" for p in rejected)
    return "\n".join(lines)


class IngestService:
    def __init__(
        self,
        client: IngestClient,
        history: UploadHistoryRecorder | None = None,
        *,
        id_factory: Callable[[], str] = lambda: uuid.uuid4().hex,
    ) -> None:
        self._client = client
        self._history = history
        self._id_factory = id_factory

    @property
    def history(self):
        return self._history

    def upload_file(self, path: str) -> UploadOutcome:
        """1 ファイルを送信する。失敗しても例外にせず結果として返す。"""
        filename = Path(path).name
        upload_id = self._id_factory()
        try:
            guess_upload_mime(filename)
            image_bytes = Path(path).read_bytes()
        except Exception as exc:  # noqa: BLE001 - 読み込み失敗も 1 件の失敗として扱う
            return UploadOutcome(filename=filename, upload_id=upload_id, ok=False, error=describe_api_error(exc))

        receipt_no: int | None = None
        history_error: str | None = None
        if self._history is not None:
            try:
                receipt_no = self._history.record_sending(upload_id, filename)
            except Exception as exc:  # noqa: BLE001 - 履歴は補助情報なので送信は続ける
                history_error = str(exc)
        try:
            response = self._client.ingest_image(image_bytes, upload_id, filename)
        except Exception as exc:  # noqa: BLE001
            outcome = UploadOutcome(filename=filename, upload_id=upload_id, ok=False, error=describe_api_error(exc))
        else:
            outcome = UploadOutcome(
                filename=filename,
                upload_id=upload_id,
                ok=True,
                image_id=str(response.get("image_id") or "") or None,
                dedup_hit=bool(response.get("dedup_hit")),
            )
        outcome = replace(outcome, receipt_no=receipt_no, history_error=history_error)
        if self._history is not None and history_error is None:
            try:
                self._history.record_outcome(outcome)
            except Exception as exc:  # noqa: BLE001
                outcome = replace(outcome, history_error=str(exc))
        return outcome
