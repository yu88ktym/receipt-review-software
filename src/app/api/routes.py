class ApiRoutes:
    """GUI が利用するローカルAPIの公開契約（URL）を一元管理するクラス。

    ローカルAPIはクラウド ``receipt_api`` と同じパスを中継する前提のため、
    ``/api/...`` 配下のパスはクラウドの現行実装と一致させる。
    ``/health`` だけはローカルAPI自身の死活確認用（クラウド側は ``/api/health``）。
    """

    def __init__(self, base: str) -> None:
        self._base = base.rstrip("/")

    @property
    def base(self) -> str:
        return self._base

    def health(self) -> str:
        """ローカルAPI自身のヘルスチェック。"""
        return f"{self._base}/health"

    def api_health(self) -> str:
        """クラウドAPI（中継先）のヘルスチェック。"""
        return f"{self._base}/api/health"

    def meta(self) -> str:
        return f"{self._base}/api/meta"

    def images(self) -> str:
        return f"{self._base}/api/images"

    def image(self, image_id: str) -> str:
        return f"{self._base}/api/images/{image_id}"

    def image_file(self, image_id: str) -> str:
        return f"{self._base}/api/images/{image_id}/file"

    def ingest(self) -> str:
        return f"{self._base}/api/images"

    def dustbox(self, image_id: str) -> str:
        return f"{self._base}/api/images/{image_id}/dustbox"

    def finalize(self, image_id: str) -> str:
        return f"{self._base}/api/images/{image_id}/finalize"

    def ocr_reprocess(self, image_id: str) -> str:
        return f"{self._base}/api/images/{image_id}/ocr:reprocess"

    def duplicate(self, image_id: str) -> str:
        return f"{self._base}/api/images/{image_id}/duplicate"

    def reverse_parent(self) -> str:
        return f"{self._base}/api/images/reverse-parent"

    def manual_quality(self, image_id: str) -> str:
        return f"{self._base}/api/images/{image_id}/manual-quality"
