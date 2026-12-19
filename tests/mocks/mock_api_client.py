# 旧import互換: モックは app.api.mocks に一本化した
from app.api.mocks.client import MockApiClient

__all__ = ["MockApiClient"]
