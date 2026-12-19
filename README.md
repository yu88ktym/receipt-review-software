# Receipt Review Software

## セットアップ

依存関係のインストール:

```bash
uv sync
```

`src/app/.env` があれば自動で読み込まれます。API を使わずに起動したい場合は、`USE_MOCK=true` を設定してください。

## 起動

```bash
PYTHONPATH=src uv run python src/app/main.py
```

## テスト

```bash
PYTHONPATH=src uv run pytest
```

## API仕様メモ

- 詳細画面の「再OCR」ボタンから `POST /api/images/{image_id}/ocr:reprocess` を実行できます。
- 確定値編集では借方科目・貸方科目を選択し、`journal_entry` を含めて確定送信します。
- `GET /api/images/{image_id}` は確定値・OCR候補値を返さないため、詳細の再取得は一覧API由来のデータを使用します。
