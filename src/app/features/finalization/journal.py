"""仕訳（JournalEntry）の組み立て・検証。PySide6 に依存しない。"""
from __future__ import annotations

DEBIT = "debit"
CREDIT = "credit"
DEFAULT_DEBIT_ACCOUNT_ID = "490"

EXPENSE_ACCOUNTS: list[dict] = [
    {"account_id": "454", "account_name": "食費", "account_type": "費用"},
    {"account_id": "455", "account_name": "外食費", "account_type": "費用"},
    {"account_id": "456", "account_name": "その他生活費", "account_type": "費用"},
    {"account_id": "458", "account_name": "趣味費", "account_type": "費用"},
    {"account_id": "459", "account_name": "交通費", "account_type": "費用"},
    {"account_id": "460", "account_name": "医療費", "account_type": "費用"},
    {"account_id": "461", "account_name": "特別費", "account_type": "費用"},
    {"account_id": "462", "account_name": "書籍費", "account_type": "費用"},
    {"account_id": "463", "account_name": "養育費", "account_type": "費用"},
    {"account_id": "464", "account_name": "経費", "account_type": "費用"},
    {"account_id": "465", "account_name": "被服費", "account_type": "費用"},
    {"account_id": "466", "account_name": "日用品費", "account_type": "費用"},
    {"account_id": "467", "account_name": "旅費", "account_type": "費用"},
    {"account_id": "490", "account_name": "雑費", "account_type": "費用"},
]
CREDIT_ACCOUNTS: list[dict] = [
    {"account_id": "101", "account_name": "現金", "account_type": "資産"},
    {"account_id": "102", "account_name": "三菱口座", "account_type": "資産"},
    {"account_id": "106", "account_name": "PASMOチャージ済み", "account_type": "資産"},
    {"account_id": "107", "account_name": "SUICAチャージ済み", "account_type": "資産"},
    {"account_id": "221", "account_name": "当月クレカ利用", "account_type": "負債"},
]


def build_journal_entry(
    total_amount: int,
    payment_method: str,
    debit_lines: list[dict] | dict,
    credit_lines: list[dict] | dict,
) -> dict:
    """確定送信用の JournalEntry を生成する。

    ``debit_lines`` / ``credit_lines`` に科目 dict を1つ渡した場合は、合計金額の1行にする。
    """
    if isinstance(debit_lines, dict):
        debit_lines = [account_line(DEBIT, debit_lines, total_amount, None)]
    if isinstance(credit_lines, dict):
        credit_lines = [
            account_line(
                CREDIT,
                credit_lines,
                total_amount,
                f"支払手段: {payment_method}" if payment_method else None,
            )
        ]
    return {
        "debit_lines": debit_lines,
        "credit_lines": credit_lines,
        "total_amount": total_amount,
        "payment_method_detail": payment_method or None,
        "is_tax_included": True,
    }


def account_line(side: str, account: dict, amount: int, memo: str | None) -> dict:
    return {
        "side": side,
        "account_id": account["account_id"],
        "account_name": account["account_name"],
        "account_type": account["account_type"],
        "amount": amount,
        "item_name": None,
        "memo": memo,
        "tax_included": True,
    }


def default_lines(total_amount: int | None, payment_method: str) -> tuple[list[dict], list[dict]]:
    """仕訳が未設定のときの初期明細（借方: 雑費、貸方: 支払方法から推定）。"""
    amount = total_amount or 0
    debit = [{
        "account_id": DEFAULT_DEBIT_ACCOUNT_ID,
        "account_name": "雑費",
        "account_type": "費用",
        "amount": amount,
        "memo": None,
    }]
    credit = [{
        "account_id": infer_credit_account_id(payment_method),
        "amount": amount,
        "memo": f"支払手段: {payment_method}" if payment_method else None,
    }]
    return debit, credit


def validate_journal(debit_lines: list[dict], credit_lines: list[dict], total_amount: int) -> str | None:
    """借方・貸方・合計金額の整合を確認し、送信できない理由を返す（問題なければ None）。"""
    debit_total = journal_lines_total(debit_lines)
    credit_total = journal_lines_total(credit_lines)
    if debit_total != credit_total:
        return "借方合計と貸方合計が一致していないため送信できません。"
    if debit_total != total_amount:
        return "仕訳合計が合計金額と一致していないため送信できません。"
    return None


def account_label(account: dict) -> str:
    return f'{account["account_id"]} {account["account_name"]}'


def account_from_line(line: dict) -> dict | None:
    account_id = line.get("account_id")
    account_name = line.get("account_name")
    account_type = line.get("account_type")
    if account_id is None or account_name is None or account_type is None:
        return None
    return {
        "account_id": str(account_id),
        "account_name": str(account_name),
        "account_type": str(account_type),
    }


def accounts_for_side(side: str) -> list[dict]:
    return EXPENSE_ACCOUNTS if side == DEBIT else CREDIT_ACCOUNTS


def default_account_id_for_side(side: str, payment_method: str) -> str:
    return DEFAULT_DEBIT_ACCOUNT_ID if side == DEBIT else infer_credit_account_id(payment_method)


def opposite_side(side: str) -> str:
    return CREDIT if side == DEBIT else DEBIT


def side_label(side: str) -> str:
    return "借方" if side == DEBIT else "貸方"


def parse_int(text: str) -> int | None:
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def journal_lines_total(lines: list[dict]) -> int:
    return sum(int(line.get("amount") or 0) for line in lines)


def infer_credit_account_id(payment_method: str) -> str:
    upper = payment_method.upper()
    if "現金" in payment_method or "CASH" in upper:
        return "101"
    if "PASMO" in upper:
        return "106"
    if "SUICA" in upper or "スイカ" in payment_method:
        return "107"
    if any(token in payment_method for token in ("口座", "振込", "引落", "デビット")):
        return "102"
    return "221"
