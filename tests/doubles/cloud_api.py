"""クラウド ``receipt_api`` の一部を真似るテスト用ダブル（標準ライブラリのみ・同一プロセス内）。

GUI → ローカルAPI → クラウド の通信テストで、ローカルAPIが中継した要求を記録・検証するために使う。
認証（``X-API-Key``）・一覧の ETag/304・手動品質の 204 など、GUI が依存する契約だけを再現する。
"""
from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self
from urllib.parse import parse_qs, urlsplit

API_KEY = "test-upstream-key"


@dataclass
class RecordedRequest:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes


@dataclass
class CloudState:
    api_key: str = API_KEY
    images: list[dict] = field(default_factory=lambda: [
        {"image_id": f"IMG-{n}", "status": "OCR_DONE", "quality_level": "NO_PROBLEM",
         "duplicate_of": None, "created_at": f"2024-01-0{n}T00:00:00Z", "updated_at": f"2024-01-0{n}T00:00:00Z"}
        for n in range(1, 4)
    ])
    requests: list[RecordedRequest] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


def _handler(state: CloudState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _record(self) -> RecordedRequest:
            parts = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            recorded = RecordedRequest(
                method=self.command,
                path=parts.path,
                query={k: v[-1] for k, v in parse_qs(parts.query).items()},
                headers={k.lower(): v for k, v in self.headers.items()},
                body=self.rfile.read(length) if length else b"",
            )
            with state.lock:
                state.requests.append(recorded)
            return recorded

        def _authorized(self, req: RecordedRequest) -> bool:
            if req.headers.get("x-api-key") == state.api_key:
                return True
            self._json(401, {"detail": {"code": "unauthorized", "message": "Invalid API key"}})
            return False

        def do_GET(self) -> None:
            req = self._record()
            if not self._authorized(req):
                return
            if req.path == "/api/health":
                self._json(200, {"ok": True})
            elif req.path == "/api/meta":
                self._json(200, {"version": "test", "use_local": True, "settings": {"list_max_page_size": 100}})
            elif req.path == "/api/images":
                self._list(req)
            else:
                self._json(404, {"detail": {"code": "not_found", "message": req.path}})

        def do_PATCH(self) -> None:
            req = self._record()
            if not self._authorized(req):
                return
            if req.path.startswith("/api/images/") and req.path.endswith("/manual-quality"):
                self.send_response(204)
                self.end_headers()
            else:
                self._json(404, {"detail": {"code": "not_found", "message": req.path}})

        def _list(self, req: RecordedRequest) -> None:
            page = int(req.query.get("page", "1"))
            page_size = int(req.query.get("page_size", "20"))
            items = [i for i in state.images if not req.query.get("status") or i["status"] == req.query["status"]]
            body = {
                "items": items[(page - 1) * page_size: page * page_size],
                "total": len(items),
                "page": page,
                "page_size": page_size,
                "max_updated_at": None,
            }
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            etag = hashlib.sha256(data).hexdigest()
            if req.headers.get("if-none-match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.end_headers()
                return
            self._json(200, body, extra_headers={"ETag": etag}, data=data)

        def _json(self, status: int, body: dict, *, extra_headers: dict | None = None, data: bytes | None = None) -> None:
            data = data if data is not None else json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:
            pass

    return Handler


class CloudDouble:
    def __init__(self, state: CloudState | None = None) -> None:
        self.state = state or CloudState()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self.state))
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._closed = False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    @property
    def requests(self) -> list[RecordedRequest]:
        with self.state.lock:
            return list(self.state.requests)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(5)

    def __exit__(self, *exc) -> None:
        self.close()
