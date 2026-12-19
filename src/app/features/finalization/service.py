"""確定・遡及修正の送信と入力の正規化。PySide6 に依存しない。"""
from __future__ import annotations

from typing import Protocol

from app.shared.models.types import FinalizeReceiptResponse

MODE_FINALIZE = "finalize"
MODE_REVISE = "revise"

# 確定できないステータス（子画像は親の確定値に従う。ゴミ箱は復元が先）
_LOCKED_STATUSES = frozenset({"FINAL_UPDATED_CHILD", "DROPPED"})


class FinalizationClient(Protocol):
    def finalize_receipt(self, image_id: str, body: dict) -> FinalizeReceiptResponse: ...

    def revise_final_receipt(self, image_id: str, body: dict) -> FinalizeReceiptResponse: ...


class CandidateRecorder(Protocol):
    def remember(self, *, store_name: str | None = None, payment_method: str | None = None) -> None: ...


def confirm_mode(status: str | None) -> str | None:
    """ステータスから送信方法を決める。確定できない場合は None。"""
    if not status or status in _LOCKED_STATUSES:
        return None
    if status == "FINAL_UPDATED":
        return MODE_REVISE
    return MODE_FINALIZE


def parse_total_amount(text: str) -> tuple[int | None, str | None]:
    text = text.strip()
    if not text:
        return None, "合計金額を入力してください。"
    try:
        return int(text), None
    except ValueError:
        return None, "合計金額は整数値を入力してください。"


def build_final_body(
    *,
    purchased_at: str,
    total_amount: int,
    store_name: str,
    payment_method: str,
    journal_entry: dict | None,
) -> dict:
    return {
        "purchased_at": purchased_at,
        "total_amount": total_amount,
        "store_name": store_name.strip(),
        "payment_method": payment_method.strip(),
        "journal_entry": journal_entry,
    }


class FinalizationService:
    def __init__(self, client: FinalizationClient, candidates: CandidateRecorder | None = None) -> None:
        self._client = client
        self._candidates = candidates

    def submit(self, image_id: str, status: str | None, body: dict) -> FinalizeReceiptResponse:
        """ステータスに応じて確定（POST）または遡及修正（PUT）を送る。"""
        mode = confirm_mode(status)
        if mode is None:
            raise ValueError(f"このステータスでは確定できません: {status}")
        if mode == MODE_REVISE:
            result = self._client.revise_final_receipt(image_id, body)
        else:
            result = self._client.finalize_receipt(image_id, body)
        if self._candidates is not None:
            try:
                self._candidates.remember(
                    store_name=body.get("store_name"),
                    payment_method=body.get("payment_method"),
                )
            except (OSError, ValueError):
                # 候補の保存失敗（書き込み不可・ファイル破損）で確定済みの結果を失敗扱いにしない
                pass
        return result
