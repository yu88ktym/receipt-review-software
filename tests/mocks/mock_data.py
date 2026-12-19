# 旧import互換: モックは app.api.mocks に一本化した
from app.api.mocks.data import DUMMY_IMAGES, DUMMY_META, make_journal_entry

__all__ = ["DUMMY_IMAGES", "DUMMY_META", "make_journal_entry"]
