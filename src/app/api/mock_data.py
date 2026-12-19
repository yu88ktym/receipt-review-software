from app.models.types import ImageMeta, ApiMetaResponse


def make_journal_entry(total_amount: int | None, payment_method: str | None, *, account_name: str = "雑費") -> dict | None:
    """モック用の簡易仕訳を生成する。"""
    if total_amount is None:
        return None
    credit_account_id = "101" if "現金" in (payment_method or "") else "221"
    credit_account_name = "現金" if credit_account_id == "101" else "当月クレカ利用"
    credit_account_type = "資産" if credit_account_id == "101" else "負債"
    return {
        "debit_lines": [
            {
                "side": "debit",
                "account_id": "490",
                "account_name": account_name,
                "account_type": "費用",
                "amount": total_amount,
                "item_name": None,
                "memo": "モック自動生成",
                "tax_included": True,
            }
        ],
        "credit_lines": [
            {
                "side": "credit",
                "account_id": credit_account_id,
                "account_name": credit_account_name,
                "account_type": credit_account_type,
                "amount": total_amount,
                "item_name": None,
                "memo": f"支払手段: {payment_method}" if payment_method else None,
                "tax_included": True,
            }
        ],
        "total_amount": total_amount,
        "payment_method_detail": payment_method,
        "is_tax_included": True,
    }

DUMMY_IMAGES: list[ImageMeta] = [
    {
        "image_id": "R-0001",
        "created_at": "2024-01-15",
        "status": "FINAL_UPDATED",
        "quality_level": "NO_PROBLEM",
        "integrity_status": "OK",
        "dedup_hit": False,
        "duplicate_of": None,
        "original_image_url": "gs://bucket/R-0001/original.jpg",
        "thumb_image_url": "gs://bucket/R-0001/thumb.jpg",
        "final_receipt": {
            "purchased_at": "2024-01-14",
            "total_amount": 3200,
            "store_name": "コンビニA",
            "payment_method": "現金",
            "is_finalized_parent": False,
            "journal_entry": make_journal_entry(3200, "現金", account_name="日用品費"),
        },
        "ocr_receipt_info": None,
    },
    {
        "image_id": "R-0002",
        "created_at": "2024-01-16",
        "status": "OCR_DONE",
        "quality_level": "OCR_LOW",
        "integrity_status": "NO_APPROACH",
        "dedup_hit": False,
        "duplicate_of": None,
        "original_image_url": "gs://bucket/R-0002/original.jpg",
        "thumb_image_url": "gs://bucket/R-0002/thumb.jpg",
        "ocr_receipt_info": {
            "purchased_at": "2024-01-15",
            "total_amount": 1500,
            "store_name": "スーパーB",
            "payment_method": "クレジット",
            "is_finalized_parent": False,
            "journal_entry": make_journal_entry(1500, "クレジット", account_name="食費"),
        },
        "final_receipt": None,
    },
    {
        "image_id": "R-0003",
        "created_at": "2024-01-17",
        "status": "INGESTED",
        "quality_level": "LOW",
        "integrity_status": "NO_APPROACH",
        "dedup_hit": False,
        "duplicate_of": None,
        "original_image_url": "gs://bucket/R-0003/original.jpg",
        "thumb_image_url": "gs://bucket/R-0003/thumb.jpg",
        "ocr_receipt_info": {
            "purchased_at": "2024-01-16",
            "total_amount": 8400,
            "store_name": "レストランC",
            "payment_method": "電子マネー",
            "is_finalized_parent": False,
            "journal_entry": make_journal_entry(8400, "電子マネー", account_name="外食費"),
        },
        "final_receipt": None,
    },
    {
        "image_id": "R-0004",
        "created_at": "2024-01-18",
        "status": "OCR_FAILED",
        "quality_level": "UNKNOWN",
        "integrity_status": "NO_APPROACH",
        "dedup_hit": True,
        "duplicate_of": "R-0003",
        "original_image_url": "gs://bucket/R-0004/original.jpg",
        "thumb_image_url": "gs://bucket/R-0004/thumb.jpg",
        "ocr_receipt_info": {
            "purchased_at": "2024-01-17",
            "total_amount": 640,
            "store_name": "カフェD",
            "payment_method": "現金",
            "is_finalized_parent": False,
            "journal_entry": make_journal_entry(640, "現金", account_name="外食費"),
        },
        "final_receipt": None,
    },
    {
        "image_id": "R-0005",
        "created_at": "2024-01-19",
        "status": "DROPPED",
        "quality_level": "NO_PROBLEM",
        "integrity_status": "OK",
        "dedup_hit": False,
        "duplicate_of": None,
        "original_image_url": "gs://bucket/R-0005/original.jpg",
        "thumb_image_url": "gs://bucket/R-0005/thumb.jpg",
        "final_receipt": {
            "purchased_at": "2024-01-18",
            "total_amount": 12000,
            "store_name": "百貨店E",
            "payment_method": "クレジット",
            "is_finalized_parent": False,
            "journal_entry": make_journal_entry(12000, "クレジット", account_name="特別費"),
        },
        "ocr_receipt_info": None,
    },
    {
        "image_id": "R-0006",
        "created_at": "2024-01-20",
        "status": "FINAL_UPDATED_CHILD",
        "quality_level": "NO_PROBLEM",
        "integrity_status": "IGNORED",
        "dedup_hit": False,
        "duplicate_of": None,
        "original_image_url": "gs://bucket/R-0006/original.jpg",
        "thumb_image_url": "gs://bucket/R-0006/thumb.jpg",
        "final_receipt": {
            "purchased_at": "2024-01-19",
            "total_amount": 5500,
            "store_name": "薬局F",
            "payment_method": "電子マネー",
            "is_finalized_parent": True,
            "journal_entry": make_journal_entry(5500, "電子マネー", account_name="医療費"),
        },
        "ocr_receipt_info": None,
    },
]

DUMMY_META: ApiMetaResponse = {
    "version": "0.1.0-test",
    "env": "test",
}
