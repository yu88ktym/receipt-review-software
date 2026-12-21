# local_api（ローカルAPI）

GUI（`src/app`）と クラウドの `receipt_api` の間に置く、利用者のPCで動く FastAPI です。
**本体は利用者が自習で実装します。** このフォルダには、GUI 側が前提にしている接続契約だけを書いています。
本体が無い間、GUI は「ローカルAPI本体が未実装」という明示的なエラーを表示し、モックやクラウドへ自動では切り替えません。

## GUI が前提にしている契約

次の3点は利用者と合意済みです（2026-12-21）。変更する場合は GUI 側とテストも合わせて変更します。

- `GET /health` は `{"ok": true, "service": "receipt-local-api"}` を返す。クラウドへの接続を待たず、ローカルAPI自身が起動していることを示す。
- クラウドの接続設定 `RECEIPT_UPSTREAM_URL` / `RECEIPT_UPSTREAM_API_KEY` はローカルAPI側で読む。GUI はキーを持たない。
- 既定ポートは `8001`。自習で手動起動する場合は、GUI を `RECEIPT_LOCAL_API_MODE=external` にするか、GUI を終了してから起動する。

### 起動（GUI の `managed` モード）

GUI は起動時に次のコマンドで子プロセスとして起動し、終了時に停止します（`src/app/runtime/local_api.py`）。

```text
python -m uvicorn local_api.main:app --app-dir src --host 127.0.0.1 --port <ポート>
```

- 作業ディレクトリは `src`。標準出力・標準エラーは利用者データ領域の `logs/local_api.log` に追記されます。
- ポートの既定は `8001`。GUI 側の環境変数 `RECEIPT_LOCAL_PORT` または設定画面で変更できます。
- 指定ポートが既に使われている場合、GUI は起動も接続もしません（別のローカルAPIの応答であっても）。
  手動で起動したAPIを使う場合は `RECEIPT_LOCAL_API_MODE=external` を設定します。
- GUI が停止するのは自分で起動した子プロセスだけです。
- 子プロセスは GUI の環境変数を引き継ぎます（`RECEIPT_UPSTREAM_URL` などもそのまま渡ります）。

### 自習で手動起動する場合

GUI の自動起動と同じ `8001` を使うため、先に GUI を終了するか、GUI 側を `external` にしてから起動します。
GUI と同じ import パス（`local_api.main:app`）で起動すると、`local_api` 内の相対 import がどちらでも同じように動きます。

```bash
# 自動リロード付き（fastapi dev には --app-dir が無いため PYTHONPATH で指定）
PYTHONPATH=src uv run fastapi dev --entrypoint local_api.main:app --host 127.0.0.1 --port 8001

# または uvicorn
uv run uvicorn local_api.main:app --app-dir src --host 127.0.0.1 --port 8001 --reload --reload-dir src/local_api
```

GUI をこの手動起動のAPIへつなぐ場合:

```bash
RECEIPT_LOCAL_API_MODE=external PYTHONPATH=src uv run python src/app/main.py
```

別のポートで起動した場合は、GUI 側にも `RECEIPT_LOCAL_PORT=<ポート>` を指定します（`fastapi dev` の既定は `8000`）。

### 死活確認

`GET /health` → `200` と次の JSON を返してください。GUI はこの `service` を見て、別のサービスへの誤接続を防ぎます。

```json
{"ok": true, "service": "receipt-local-api"}
```

クラウドへの接続を待たずにすぐ返してください。ローカルAPI自身が起動していることだけを示します（クラウド側の確認は `GET /api/health` の中継）。
GUI は1回の確認を1秒で打ち切ります。`/health` がクラウドを待つと、クラウドが遅い・止まっているときに GUI が起動できず、
「/health はクラウドへの接続を待たずにすぐ返してください」というエラーになります。
`/health` が無い（`404`）場合は、待たずに「GET /health がありません」という未実装のエラーになります。

### 中継する API（`/api/...`）

パス・HTTPメソッド・ステータス・本文はクラウド `receipt_api` と同じにします。GUI が使うもの:

| メソッド | パス | 備考 |
| --- | --- | --- |
| GET | `/api/health` | クラウドの死活確認 |
| GET | `/api/meta` | |
| GET | `/api/images` | `page,page_size,q,status,quality_level,exclude_dup,since,until,sort`。`ETag` / `If-None-Match` → `304`（本文なし） |
| POST | `/api/images` | multipart `image`（JPEG/PNG/PDF）、`X-Upload-Id` ヘッダーは冪等キー |
| GET | `/api/images/{image_id}` | 薄い詳細 |
| GET | `/api/images/{image_id}/file?variant=thumb\|original` | 画像バイナリ |
| POST / DELETE | `/api/images/{image_id}/dustbox` | |
| POST / PUT | `/api/images/{image_id}/finalize` | 確定・修正 |
| POST | `/api/images/{image_id}/ocr:reprocess` | |
| POST / DELETE | `/api/images/{image_id}/duplicate` | JSON `{"parent_id": ...}` |
| POST | `/api/images/reverse-parent` | |
| PATCH | `/api/images/{image_id}/manual-quality` | `204`（本文なし） |

エラー時、GUI は本文の `detail.code` / `detail.message`（クラウドと同じ形）を画面に表示します。

### クラウドの URL・APIキー

ローカルAPI側の設定です。

| 環境変数 | 内容 |
| --- | --- |
| `RECEIPT_UPSTREAM_URL` | クラウド `receipt_api` のオリジン（例: `https://example.com`）。末尾に `/api` は付けず、中継時に `/api/...` のパスをそのまま付けます。 |
| `RECEIPT_UPSTREAM_API_KEY` | クラウドの APIキー。クラウドへの要求に `X-API-Key` ヘッダーで付けます。 |

- GUI はキーを持たず、子プロセスの環境にも追加しません。`src/app/.env` の `API_BASE_URL` / `API_KEY` は GUI では使わないため、
  ローカルAPI側の設定（環境変数、またはローカルAPI用の `.env`）へ移してください。`.env` は `.gitignore` 済みです。
- 手動起動と GUI の自動起動（作業ディレクトリは `src`）のどちらでも読めるよう、`.env` を使う場合は
  作業ディレクトリではなく `main.py` の場所を基準にパスを決めると確実です。

### パッケージの境界

- `local_api` は `app`（GUI）を import しない。
- GUI は `local_api` や `receipt_api` の内部実装を import しない（HTTP だけでつながる）。

`tests/test_package_boundaries.py` がこの境界を確認します。

## テスト

- `tests/test_local_api_runtime.py`: GUI 側の起動・停止・ポート競合を、テスト用ダブル（`tests/doubles/`）で確認します。
- `tests/test_local_api_chain.py`: GUI → ローカルAPI → クラウド（テスト用ダブル）の通信テスト。
  GUI と同じ方法でローカルAPIを子プロセス起動し、`RECEIPT_UPSTREAM_URL` / `RECEIPT_UPSTREAM_API_KEY` にテスト用ダブルを指定します。
  - `src/local_api/main.py` が無い間、または `GET /health` が無い（`404`）間は、全体が「未実装」としてスキップされます。
  - `/health` があれば、契約（識別・クラウドを待たないこと）を常に確認し、違っていれば失敗します。
  - 中継のテストは、`/openapi.json` に必要なルート（例: `GET /api/images`）が無い間はルート名付きでスキップされ、
    実装すると自動で実行されます。どのルートが足りないかは次で確認できます。

```bash
QT_QPA_PLATFORM=offscreen uv run pytest -q -rs tests/test_local_api_chain.py
```
