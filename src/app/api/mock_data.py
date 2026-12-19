# 旧import互換: app.api.mocks.data へ移動
from app.api.mocks.data import DUMMY_IMAGES, DUMMY_META, make_journal_entry

__all__ = ["DUMMY_IMAGES", "DUMMY_META", "make_journal_entry"]
