"""ローカルAPIの代わりに ``/health`` だけを返すテスト用ダブル（標準ライブラリのみ）。

GUI 側の子プロセス管理（起動・識別確認・停止・ポート競合）を確かめるためのもので、
``/api/...`` の中継は実装しない（ローカルAPI本体は利用者が実装する）。

スクリプトとして実行すると子プロセス用のサーバー、import すると同一プロセス内のサーバーとして使える。
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self

SERVICE = "receipt-local-api"


def _handler(service: str | None, ok: bool, delay: float = 0.0, health: bool = True) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if health and self.path == "/health":
                time.sleep(delay)  # クラウドの応答を待つ誤った実装の再現用
                body: dict = {"ok": ok}
                if service is not None:
                    body["service"] = service
                self._send(200, body)
            else:
                self._send(404, {"detail": {"code": "double.not_implemented",
                                            "message": "テスト用ダブルは /health 以外を実装していません"}})

        def _send(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:
            pass

    return Handler


class HealthServer:
    """同一プロセス内で動かす ``/health`` サーバー（既存ポートの占有役）。"""

    def __init__(
        self, port: int = 0, *, service: str | None = SERVICE, ok: bool = True, delay: float = 0.0, health: bool = True,
    ) -> None:
        self._server = ThreadingHTTPServer(("127.0.0.1", port), _handler(service, ok, delay, health))
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--service", default=SERVICE)
    parser.add_argument("--not-ok", action="store_true")
    parser.add_argument("--exit-code", type=int, default=None, help="サーバーを起動せずにこのコードで終了する")
    parser.add_argument("--ignore-term", action="store_true", help="SIGTERM を無視する（強制終了の確認用）")
    parser.add_argument("--health-delay", type=float, default=0.0, help="/health の応答をこの秒数だけ遅らせる")
    parser.add_argument("--no-health", action="store_true", help="/health を実装していない（404 を返す）")
    args = parser.parse_args(argv)

    if args.exit_code is not None:
        print(f"double: exiting with {args.exit_code}", flush=True)
        return args.exit_code
    if args.ignore_term:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), _handler(args.service, not args.not_ok, args.health_delay, not args.no_health))
    print(f"double: listening on {args.port}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
