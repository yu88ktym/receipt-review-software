# Receipt Review Software

レシート画像の確認・確定を行う PySide6 製のデスクトップGUIです。
GUI はローカルAPI（既定 `http://127.0.0.1:8001`）とだけ通信し、クラウドの `receipt_api` への中継はローカルAPIが担当します。

```text
GUI（src/app） ──HTTP──▶ ローカルAPI（src/local_api） ──HTTP──▶ クラウド receipt_api
```

## セットアップ

依存関係のインストール:

```bash
uv sync
```

通常のGUI配布物に Streamlit 版（`receipt_review_console`）は含みません。

## 起動

```bash
PYTHONPATH=src uv run python src/app/main.py
```

接続方法は環境変数（または `src/app/.env`）と設定画面の「通信設定」で切り替えます。環境変数が優先されます。

| 設定 | 値 | 動作 |
| --- | --- | --- |
| `RECEIPT_LOCAL_API_MODE` | `managed`（既定） | GUI がローカルAPIを子プロセスで起動し、`GET /health` の応答とサービス識別を確認してから接続します。終了時は自分が起動した子プロセスだけを停止します。 |
| | `external` | 手動で起動したローカルAPIへ接続します。`/health` のサービス識別が一致しない場合は接続しません。終了時に停止しません。自習でローカルAPIを手動起動する場合に使います。 |
| `USE_MOCK` | `true` | 通信せず、画面確認用のモックデータで起動します。 |
| `RECEIPT_LOCAL_PORT` | 既定 `8001` | ローカルAPIのポート（接続先は常に `127.0.0.1`）。 |

- `managed` では、指定ポートを既に別のプロセスが使っている場合は接続せずエラーを表示します（誤接続防止）。
  ローカルAPIを `8001` で手動起動する場合は、GUI を `external` にするか、GUI を終了してから起動してください。
- ローカルAPI本体（`src/local_api/main.py` の `app`）が未実装の場合は、起動せずに「未実装」のエラーを表示します。モックやクラウドへ自動では切り替えません。
- ローカルAPIの起動ログは利用者データ領域の `logs/local_api.log` に出力します。
- クラウドの URL・APIキーはローカルAPI側の設定（`RECEIPT_UPSTREAM_URL` / `RECEIPT_UPSTREAM_API_KEY`）です。GUI は `src/app/.env` の `API_BASE_URL` / `API_KEY` を読みません。
- ローカルAPIとの接続契約は [src/local_api/README.md](src/local_api/README.md) を参照してください。

## 利用者データと旧データの移行

設定・店名や支払方法の自動補完・アップロード履歴は、実行ファイルと同じ場所ではなく利用者ごとの領域に保存します。

- Linux: `$XDG_DATA_HOME/receipt-review-software`（既定 `~/.local/share/receipt-review-software`）
- Windows: `%APPDATA%\receipt-review-software`
- macOS: `~/Library/Application Support/receipt-review-software`
- 環境変数 `RECEIPT_REVIEW_DATA_DIR` で変更できます。

設定画面の「旧データを移行」で、旧GUIの `settings.json`（リポジトリ直下）と Streamlit 版の
`settings.json`・`autocomplete.json`・`data/upload_log.db` を取り込めます。
Streamlit 版の場所は `RECEIPT_REVIEW_CONSOLE_DIR` で指定でき、未指定ならリポジトリと同じ階層の `receipt_review_console` を探します。
移行前に移行元と現在のデータを `backup/<日時>/` へ複製し、既存の値・履歴は上書きしません。移行元のファイルは変更・削除しません。

## テスト

```bash
QT_QPA_PLATFORM=offscreen uv run pytest -q
```

- `tests/doubles/` のテスト用ダブル（`/health` だけを返すサーバー、クラウドAPIの代替）で、子プロセスの起動・停止・ポート競合を確認します。
- GUI→ローカルAPI→クラウドの通信テスト（`tests/test_local_api_chain.py`）は、ローカルAPI本体（`src/local_api/main.py`）を実装するまで skip されます。
  `GET /health` を実装すると `/health` の契約を確認し、中継のテストは必要なルートを実装するまでルート名付きで skip されます（`-rs` で表示）。
- 本番クラウドへ接続するテストは通常実行に含めません。実行する場合は、ローカルAPI側の接続設定を用意したうえで次を明示します。

```bash
RECEIPT_LIVE_TEST=1 QT_QPA_PLATFORM=offscreen uv run pytest -q -m live
```

## API仕様メモ

- 詳細画面の「再OCR」ボタンから `POST /api/images/{image_id}/ocr:reprocess` を実行できます。
- 確定値編集では借方科目・貸方科目を選択し、`journal_entry` を含めて確定送信します。
- `GET /api/images/{image_id}` は確定値・OCR候補値を返さないため、詳細の再取得は一覧API由来のデータを使用します。
- 一覧は `GET /api/images` に `page,page_size,q,status,quality_level,exclude_dup,since,until,sort` を渡してサーバー側でページングし、`total` で画面のページ数を決めます。キーワード検索は `q`（OCRテキストの部分一致）です。
- ETag は検索条件・ページごとに保持し、`304` は前回の一覧を再利用、`200` の空一覧はキャッシュを空にします。
- 手動品質は `PATCH /api/images/{image_id}/manual-quality`（`204`、本文なし）で `is_receipt` / `is_text_legible` を送ります。
- CSV は一覧API（`FINAL_UPDATED`・重複除外・全ページ）の確定値から、BOM付きUTF-8で作成します。
- アップロードは JPEG / PNG / PDF のみ選択できます（WEBP / HEIC は対応方針が決まるまで対象外）。
