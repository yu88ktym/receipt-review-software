"""アップロード可能なファイル種別（拡張子 ↔ MIME）の対応表。

``receipt_api`` の ``POST /api/images`` が受け付ける JPEG / PNG / PDF のみを扱う。
WEBP / HEIC は対応方針が決まるまで選択肢に出さない。
"""
from __future__ import annotations

from pathlib import PurePath

from app.api.errors import UnsupportedUploadTypeError

UPLOAD_MIME_BY_EXTENSION: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".pdf": "application/pdf",
}

UPLOAD_FILE_DIALOG_FILTER = "対応ファイル (*.jpg *.jpeg *.png *.pdf)"


def guess_upload_mime(filename: str) -> str:
    """ファイル名の拡張子から送信用 MIME を返す。対象外なら例外を送出する。"""
    suffix = PurePath(filename).suffix.lower()
    try:
        return UPLOAD_MIME_BY_EXTENSION[suffix]
    except KeyError:
        supported = ", ".join(sorted(UPLOAD_MIME_BY_EXTENSION))
        raise UnsupportedUploadTypeError(
            f"未対応のファイル形式です: {filename!r}（対応: {supported}）"
        ) from None


def is_supported_upload(filename: str) -> bool:
    return PurePath(filename).suffix.lower() in UPLOAD_MIME_BY_EXTENSION
