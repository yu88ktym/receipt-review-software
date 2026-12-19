# 再OCR指示 API 詳細仕様書

## 1. 目的

詳細画面上の「再OCR」操作により、既に保存済みのレシート画像に対してOCRを再実行し、OCR候補値を更新するためのAPI仕様を定義する。

本書は、現在の receipt-api 実装に準拠した外部連携仕様である。

## 2. 対象エンドポイント

| 項目 | 内容 |
| --- | --- |
| Method | POST |
| Path | /api/images/{image_id}/ocr:reprocess |
| 認証 | 必須 |
| 認証方式 | X-API-Key ヘッダー |
| リクエストボディ | なし |
| 同期/非同期 | 同期 |
| 主用途 | 保存済み画像の再OCR実行 |

補足:

- image_id には画面上のレシートIDを指定する。
- 本APIはジョブ登録APIではなく、OCR再実行完了後にレスポンスを返す同期APIである。
- 同一画像に対して複数回実行は可能だが、毎回再OCR処理が走るため厳密な冪等APIではない。

## 3. リクエスト仕様

### 3.1 パスパラメータ

| パラメータ名 | 型 | 必須 | 説明 |
| --- | --- | --- | --- |
| image_id | string | 必須 | 再OCR対象の画像ID |

### 3.2 ヘッダー

| ヘッダー名 | 必須 | 説明 |
| --- | --- | --- |
| X-API-Key | 必須 | APIキー |

### 3.3 リクエストボディ

なし

### 3.4 リクエスト例

```http
POST /api/images/01KSC97N5ZDGJNVWAEHFNZGXQG/ocr:reprocess HTTP/1.1
Host: <api-host>
X-API-Key: <api-key>
```

### 3.5 curl 例

```bash
curl -X POST \
  "https://<api-host>/api/images/01KSC97N5ZDGJNVWAEHFNZGXQG/ocr:reprocess" \
  -H "X-API-Key: <api-key>"
```

## 4. サーバ処理仕様

本API呼び出し時、サーバは以下を実施する。

1. 指定 image_id の画像メタデータを取得する。
2. ゴミ箱移動済みでないことを確認する。
3. 原本画像がストレージ上に存在することを確認する。
4. 原本画像を使って OCR を再実行する。
5. OCRレイアウト保存データを更新する。
6. OCR結果を最新内容で上書きする。
7. updated_at を更新する。
8. rev をインクリメントする。
9. status と quality_level を再計算して返却する。

### 4.1 更新対象

- ocr_result
- OCRレイアウト保存データ
- updated_at
- rev

### 4.2 更新しない項目

- final_receipt

補足:

- final_receipt はユーザー確定値として扱うため、再OCRでは変更しない。

## 5. 成功レスポンス仕様

### 5.1 ステータスコード

- 200 OK

### 5.2 レスポンスボディ

| 項目 | 型 | 説明 |
| --- | --- | --- |
| ok | boolean | API処理が正常終了したことを示す |
| image_id | string | 再OCR対象の画像ID |
| status | string | 再OCR後に再計算された画像ステータス |
| quality_level | string | 再OCR後に再計算された品質レベル |
| ocr_failed | boolean \| null | OCR失敗扱いかどうか |

### 5.3 レスポンス例

```json
{
  "ok": true,
  "image_id": "01KSC97N5ZDGJNVWAEHFNZGXQG",
  "status": "OCR_DONE",
  "quality_level": "NO_PROBLEM",
  "ocr_failed": false
}
```

### 5.4 status の代表値

- OCR_DONE
- OCR_FAILED
- FINAL_UPDATED
- FINAL_UPDATED_CHILD

補足:

- ゴミ箱移動済み画像は本APIでエラーになるため、成功レスポンスで DROPPED は通常返らない。

### 5.5 quality_level の代表値

- NO_PROBLEM
- OCR_LOW
- LOW
- UNKNOWN

### 5.6 成功時の判定ルール

- HTTP 200 かつ ocr_failed = false
  - 再OCR完了かつ OCR結果あり
- HTTP 200 かつ ocr_failed = true
  - 再OCR処理自体は完了したが、OCR結果は失敗扱い

## 6. エラー仕様

### 6.1 認証エラー

#### ステータスコード

- 401 Unauthorized

#### レスポンス例: APIキー未指定

```json
{
  "detail": {
    "code": "unauthorized",
    "message": "Missing API key"
  }
}
```

#### レスポンス例: APIキー不正

```json
{
  "detail": {
    "code": "unauthorized",
    "message": "Invalid API key"
  }
}
```

### 6.2 対象画像が存在しない

#### ステータスコード

- 404 Not Found

#### レスポンス例

```json
{
  "detail": {
    "code": "ror.image_missing",
    "message": "01KSC97N5ZDGJNVWAEHFNZGXQG"
  }
}
```

### 6.3 業務エラー

#### ステータスコード

- 422 Unprocessable Entity

#### ケース1: ゴミ箱移動済み

```json
{
  "detail": {
    "code": "ror.already_dropped",
    "message": "01KSC97N5ZDGJNVWAEHFNZGXQG"
  }
}
```

#### ケース2: 原本画像が存在しない

```json
{
  "detail": {
    "code": "ror.original_missing",
    "message": "01KSC97N5ZDGJNVWAEHFNZGXQG"
  }
}
```

### 6.4 サーバ内部エラー

#### ステータスコード

- 500 Internal Server Error

#### レスポンス例

```json
{
  "detail": {
    "code": "internal_error",
    "message": "..."
  }
}
```

### 6.5 クライアント実装時の注意

現行実装では、404/422 の message に人間向け文言ではなく image_id が返るケースがある。
したがって、クライアント側では detail.message ではなく detail.code を主判定に使用すること。

推奨表示文言:

| code | 推奨画面表示 |
| --- | --- |
| unauthorized | 認証に失敗しました |
| ror.image_missing | 対象レシートが見つかりません |
| ror.already_dropped | ゴミ箱に移動済みのため再OCRできません |
| ror.original_missing | 原本画像が存在しないため再OCRできません |
| internal_error | 再OCR処理に失敗しました |

## 7. 画面実装ガイド

### 7.1 推奨フロー

1. 詳細画面で「再OCR」ボタン押下
2. 二重送信防止のためボタンを一時的に無効化
3. POST /api/images/{image_id}/ocr:reprocess を呼び出す
4. 成功時はレスポンスの status, quality_level, ocr_failed を反映する
5. あわせて詳細表示中のOCR候補値を再取得する
6. エラー時は code に応じたメッセージを表示する
7. 最後にボタンを再度有効化する

### 7.2 重要な再読込仕様

現在の GET /api/images/{image_id} は、以下の項目を返さない。

- ocr_text
- ocr_receipt_info
- final_receipt

このため、詳細画面で以下のような OCR 候補値を表示している場合、再OCR後に GET /api/images/{image_id} だけを再取得しても値は更新されない。

- 購入日
- 店名
- 合計金額
- 支払方法

そのため、再OCR後に OCR 候補値まで画面へ反映したい場合は、現在画面が参照している一覧系データソースを再取得すること。

再取得候補:

- GET /api/images
- GET /api/images:changes

### 7.3 実装上の解釈

- 画面が一覧データを保持して詳細表示している場合は、対象レコードを一覧APIから再取得して差し替える。
- 画面が詳細API単独で表示している場合は、将来的に OCR 候補値込みの詳細取得API追加を検討してよい。

## 8. フロントエンド判定ルール

| 条件 | 解釈 |
| --- | --- |
| HTTP 200 かつ ocr_failed = false | 再OCR完了 |
| HTTP 200 かつ ocr_failed = true | 再OCR処理は完了したが OCR 結果は失敗 |
| HTTP 404 | 対象レシートなし |
| HTTP 422 | 業務上再OCR不可 |
| HTTP 500 | サーバ内部エラー |

## 9. 非機能・補足事項

- Request Body は不要。
- OCRエンジン種別はサーバ設定で決まるため、クライアント指定は不要。
- API呼び出し成功と OCR成功は同義ではないため、ocr_failed の確認を必須とする。
- 本仕様は現在実装ベースのため、将来のレスポンス拡張時は後方互換性を確認すること。