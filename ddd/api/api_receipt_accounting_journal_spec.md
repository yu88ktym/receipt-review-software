# レシート会計仕訳 API 詳細仕様書

## 1. 目的

OCR結果および確定送信内容に、家計管理用の複式簿記仕訳情報を追加した後のAPI利用仕様を定義する。

本書はAPI利用者向けに、以下を明確にする。

- APIレスポンスに追加された `journal_entry` の構造
- 確定送信APIで `journal_entry` を指定する方法
- `journal_entry` を省略した場合の自動生成ルール
- 保存済みデータに旧形式と新形式が混在する場合の互換利用方法
- GCSとFirestore/SQLiteに実際に保存される内容

## 2. 重要な前提

現在の実装では、確定送信情報 `final_receipt` はGCSオブジェクトではなく、画像メタデータとしてFirestoreに保存される。ローカル開発モードでは同じ構造をSQLiteにJSONとして保存する。

GCSに保存されるものは以下である。

| 種別 | GCSオブジェクトキー | 内容 |
| --- | --- | --- |
| 原本画像 | `originals/{image_id}.jpg` | アップロードされた画像。PDFの場合は1ページ目をJPEG化したもの |
| サムネイル | `thumbs/{image_id}.jpg` | 表示用サムネイルJPEG |
| OCRレイアウト | `ocr_layouts/{image_id}.csv.gz` | OCR全文テキストと単語座標をCSV化してgzip圧縮したもの |

`final_receipt`、`ocr_receipt_info`、`journal_entry` はGCSの `ocr_layouts` には保存されない。これらはFirestore/SQLite上の画像メタデータに保存され、APIレスポンスとして返却される。

## 3. 影響を受けるAPI

| API | 変更内容 |
| --- | --- |
| `GET /api/images` | `items[].ocr_receipt_info` と `items[].final_receipt` に `journal_entry` が追加される |
| `GET /api/images:changes` | `GET /api/images` と同じ `ImageSummary` 形式で `journal_entry` が返る |
| `POST /api/images/{image_id}/finalize` | リクエストボディで任意の `journal_entry` を受け付ける。省略時は自動生成する |
| `PUT /api/images/{image_id}/finalize` | リクエストボディで任意の `journal_entry` を受け付ける。省略時は自動生成する |
| `POST /api/images/{image_id}/ocr:reprocess` | 再OCR後の `ocr_receipt_info.journal_entry` を更新する。`final_receipt` は変更しない |
| `GET /api/images/{image_id}` | 変更なし。単体詳細取得では `ocr_receipt_info` と `final_receipt` は返さない |

すべての対象APIは `X-API-Key` ヘッダーによる認証が必要である。

## 4. ReceiptInfo レスポンス仕様

`ocr_receipt_info` と `final_receipt` は共通の `ReceiptInfo` 形式で返る。

| フィールド | 型 | null | 説明 |
| --- | --- | --- | --- |
| `purchased_at` | string | 可 | 購入日時。ISO 8601文字列 |
| `store_name` | string | 可 | 店舗名 |
| `total_amount` | integer | 可 | 税込合計額。円の整数 |
| `payment_method` | string | 可 | OCRまたは利用者入力から得た決済手段の文字列 |
| `is_finalized_parent` | boolean | 不可 | 親画像の確定送信・遡及修正から子画像へ伝播された確定値の場合 `true`。OCR候補値では通常 `false` |
| `journal_entry` | object | 可 | 家計管理用の複式簿記仕訳。旧形式データまたは生成不可の場合は `null` |

## 5. JournalEntry レスポンス仕様

`journal_entry` はレシート1枚に対応する仕訳である。借方は費用、貸方は資産または負債として扱う。

| フィールド | 型 | null | 説明 |
| --- | --- | --- | --- |
| `debit_lines` | array | 不可 | 借方行。主に費用科目 |
| `credit_lines` | array | 不可 | 貸方行。主に資産または負債科目 |
| `total_amount` | integer | 可 | 仕訳全体の税込合計額 |
| `payment_method_detail` | string | 可 | レシートまたは確定送信で指定された決済手段の元文字列 |
| `is_tax_included` | boolean | 不可 | 税込金額として扱う場合 `true`。現在は `true` を返す |

### 5.1 JournalLine 仕様

| フィールド | 型 | null | 説明 |
| --- | --- | --- | --- |
| `side` | string | 不可 | `debit` または `credit` |
| `account_id` | string | 可 | 勘定科目ID |
| `account_name` | string | 不可 | 勘定科目名 |
| `account_type` | string | 不可 | `費用`、`資産`、`負債` のいずれか |
| `amount` | integer | 不可 | 金額。円の整数 |
| `item_name` | string | 可 | 明細名。合計行や科目集約行では `null` |
| `memo` | string | 可 | 補足情報 |
| `tax_included` | boolean | 不可 | 税込金額として扱う場合 `true` |

## 6. 画像一覧・差分取得のレスポンス例

`GET /api/images` と `GET /api/images:changes` では、`items[]` 内に以下の形式で返る。

```json
{
  "image_id": "01KSC97N5ZDGJNVWAEHFNZGXQG",
  "upload_id": "upload-001",
  "sha256": "d2c7...",
  "original_image_url": "originals/01KSC97N5ZDGJNVWAEHFNZGXQG.jpg",
  "thumb_image_url": "thumbs/01KSC97N5ZDGJNVWAEHFNZGXQG.jpg",
  "duplicate_of": null,
  "dedup_hit": false,
  "status": "FINAL_UPDATED",
  "quality_level": "NO_PROBLEM",
  "integrity_status": "OK",
  "ocr_text": "DAISO\n合計 993\n楽天ペイ",
  "ocr_receipt_info": {
    "purchased_at": "2026-05-16T04:39:00+09:00",
    "store_name": "DAISO",
    "total_amount": 993,
    "payment_method": "楽天ペイ",
    "is_finalized_parent": false,
    "journal_entry": {
      "debit_lines": [
        {
          "side": "debit",
          "account_id": "466",
          "account_name": "日用品費",
          "account_type": "費用",
          "amount": 993,
          "item_name": null,
          "memo": "税込合計額を単一科目へ分類",
          "tax_included": true
        }
      ],
      "credit_lines": [
        {
          "side": "credit",
          "account_id": "221",
          "account_name": "当月クレカ利用",
          "account_type": "負債",
          "amount": 993,
          "item_name": null,
          "memo": "支払手段: 楽天ペイ",
          "tax_included": true
        }
      ],
      "total_amount": 993,
      "payment_method_detail": "楽天ペイ",
      "is_tax_included": true
    }
  },
  "final_receipt": {
    "purchased_at": "2026-05-16T04:39:00+09:00",
    "store_name": "DAISO",
    "total_amount": 993,
    "payment_method": "楽天ペイ",
    "is_finalized_parent": false,
    "journal_entry": {
      "debit_lines": [
        {
          "side": "debit",
          "account_id": "466",
          "account_name": "日用品費",
          "account_type": "費用",
          "amount": 993,
          "item_name": null,
          "memo": "税込合計額を単一科目へ分類",
          "tax_included": true
        }
      ],
      "credit_lines": [
        {
          "side": "credit",
          "account_id": "221",
          "account_name": "当月クレカ利用",
          "account_type": "負債",
          "amount": 993,
          "item_name": null,
          "memo": "支払手段: 楽天ペイ",
          "tax_included": true
        }
      ],
      "total_amount": 993,
      "payment_method_detail": "楽天ペイ",
      "is_tax_included": true
    }
  },
  "ocr_failed": false,
  "created_at": "2026-05-16T04:40:00+09:00",
  "updated_at": "2026-05-16T04:45:00+09:00",
  "rev": 2
}
```

旧形式で保存された画像では、APIレスポンス上は次のように `journal_entry` が `null` になる。

```json
{
  "final_receipt": {
    "purchased_at": "2026-05-03T10:00:00+09:00",
    "store_name": "Store A",
    "total_amount": 1200,
    "payment_method": "cash",
    "is_finalized_parent": false,
    "journal_entry": null
  }
}
```

## 7. 確定送信 API

### 7.1 自動生成を利用する場合

`journal_entry` を省略するか `null` を指定すると、サーバが `total_amount`、`payment_method`、`store_name` から仕訳を自動生成する。

```http
POST /api/images/01KSC97N5ZDGJNVWAEHFNZGXQG/finalize HTTP/1.1
Host: <api-host>
X-API-Key: <api-key>
Content-Type: application/json
```

```json
{
  "purchased_at": "2026-05-16T04:39:00+09:00",
  "store_name": "DAISO",
  "total_amount": 993,
  "payment_method": "楽天ペイ",
  "journal_entry": null
}
```

成功レスポンスは従来どおりである。

```json
{
  "ok": true,
  "image_id": "01KSC97N5ZDGJNVWAEHFNZGXQG"
}
```

### 7.2 明示的に仕訳を送信する場合

利用者側で科目を確定している場合は `journal_entry` を指定できる。指定された仕訳は自動生成より優先される。

```json
{
  "purchased_at": "2026-05-16T04:39:00+09:00",
  "store_name": "スーパーA",
  "total_amount": 1200,
  "payment_method": "現金",
  "journal_entry": {
    "debit_lines": [
      {
        "side": "debit",
        "account_id": "454",
        "account_name": "食費",
        "account_type": "費用",
        "amount": 1200,
        "item_name": null,
        "memo": null,
        "tax_included": true
      }
    ],
    "credit_lines": [
      {
        "side": "credit",
        "account_id": "101",
        "account_name": "現金",
        "account_type": "資産",
        "amount": 1200,
        "item_name": null,
        "memo": "支払手段: 現金",
        "tax_included": true
      }
    ],
    "total_amount": 1200,
    "payment_method_detail": "現金",
    "is_tax_included": true
  }
}
```

### 7.3 PUTでの遡及修正

`PUT /api/images/{image_id}/finalize` も同じリクエスト形式である。

遡及修正時に `journal_entry` を省略または `null` にすると、修正後の `total_amount`、`payment_method`、`store_name` から再生成される。親画像を修正した場合、子画像の `final_receipt` にも同じ値が伝播され、子画像側では `is_finalized_parent=true` になる。

## 8. 自動仕訳生成ルール

### 8.1 借方

借方は費用科目で記録する。

OCRで明細と明細ごとの勘定科目が得られ、明細合計が税込合計額と大きく乖離しない場合は、同じ科目ごとに集約して複数の借方行を作成する。

明細がない場合、または明細合計が税込合計額と大きく乖離する場合は、税込合計額を単一の費用科目に分類する。

`total_amount` が `null` で、利用可能な明細金額もない場合、`journal_entry` は生成されず `null` になる。

### 8.2 貸方

貸方は決済手段に応じて、資産または負債で記録する。

| payment_method に含まれる文字列 | 貸方科目ID | 貸方科目名 | 区分 |
| --- | --- | --- | --- |
| `現金`、`cash` | `101` | `現金` | 資産 |
| `PASMO` | `106` | `PASMOチャージ済み` | 資産 |
| `SUICA`、`スイカ` | `107` | `SUICAチャージ済み` | 資産 |
| `口座`、`振込`、`引落`、`デビット` | `102` | `三菱口座` | 資産 |
| 上記以外 | `221` | `当月クレカ利用` | 負債 |

楽天ペイ、クレジットカード、その他電子決済など、上記の資産科目に明示的に該当しない決済手段は、貸方 `当月クレカ利用` に統一する。元の決済手段の文字列は `payment_method` と `journal_entry.payment_method_detail`、または貸方行の `memo` に残る。

### 8.3 費用科目マスタ

自動分類で使用する費用科目は以下である。未知または判断不能な場合は `雑費` に分類する。

| 科目ID | 科目名 |
| --- | --- |
| `402` | 住居費 |
| `403` | 電気代 |
| `404` | 水道代 |
| `405` | ガス代 |
| `406` | 保険料 |
| `407` | 通信費 |
| `408` | 教育費 |
| `454` | 食費 |
| `455` | 外食費 |
| `456` | その他生活費 |
| `458` | 趣味費 |
| `459` | 交通費 |
| `460` | 医療費 |
| `461` | 特別費 |
| `462` | 書籍費 |
| `463` | 養育費 |
| `464` | 経費 |
| `465` | 被服費 |
| `466` | 日用品費 |
| `467` | 旅費 |
| `490` | 雑費 |

`交際費` が入力された場合は、互換運用上 `特別費` として扱う。

## 9. 保存内容

### 9.1 Firestore/SQLiteの保存内容: 旧形式

変更前に保存された `final_receipt` は、概ね以下の形式である。

```json
{
  "final_receipt": {
    "purchased_at": "<Firestore Timestamp または ISO 8601 string>",
    "store_name": "Store A",
    "total_amount": 1200,
    "payment_method": "cash",
    "is_finalized_parent": false
  }
}
```

旧形式には `journal_entry` が存在しない。旧形式を読み込んだ場合、APIレスポンスでは `journal_entry: null` として扱う。

### 9.2 Firestore/SQLiteの保存内容: 新形式

変更後に保存または更新された `final_receipt` は、以下のように `journal_entry` を持つ。

```json
{
  "final_receipt": {
    "purchased_at": "<Firestore Timestamp または ISO 8601 string>",
    "store_name": "DAISO",
    "total_amount": 993,
    "payment_method": "楽天ペイ",
    "is_finalized_parent": false,
    "journal_entry": {
      "debit_lines": [
        {
          "side": "debit",
          "account_id": "466",
          "account_name": "日用品費",
          "account_type": "費用",
          "amount": 993,
          "item_name": null,
          "memo": "税込合計額を単一科目へ分類",
          "tax_included": true
        }
      ],
      "credit_lines": [
        {
          "side": "credit",
          "account_id": "221",
          "account_name": "当月クレカ利用",
          "account_type": "負債",
          "amount": 993,
          "item_name": null,
          "memo": "支払手段: 楽天ペイ",
          "tax_included": true
        }
      ],
      "total_amount": 993,
      "payment_method_detail": "楽天ペイ",
      "is_tax_included": true
    }
  }
}
```

`ocr_result.receipt_info` も同じ `ReceiptInfo` 形式で保存される。ただし、OCR候補値であるため `is_finalized_parent` は通常 `false` であり、再OCRで更新されても `final_receipt` は変更されない。

### 9.3 GCSのOCRレイアウト保存内容

GCSの `ocr_layouts/{image_id}.csv.gz` は、gzip圧縮されたCSVであり、展開後の概形は以下である。

```text
#meta:engine=<engine>
#meta:engine_version=<engine_version>
#meta:schema_version=<schema_version>
#meta:format=<format>
#text_begin
<OCR全文テキスト>
#text_end
bbox_text,v0x,v0y,v1x,v1y,v2x,v2y,v3x,v3y
<word_text>,<v0x>,<v0y>,<v1x>,<v1y>,<v2x>,<v2y>,<v3x>,<v3y>
```

このCSVには `final_receipt`、`ocr_receipt_info`、`journal_entry` は含まれない。API利用者が会計仕訳を取得する場合は、GCSオブジェクトではなく `GET /api/images` または `GET /api/images:changes` を使用する。

## 10. 旧形式と新形式が混在する場合の互換利用方法

### 10.1 API利用者の基本方針

API利用者は、`journal_entry` を必ず nullable として扱う。

```ts
type ReceiptInfo = {
  purchased_at: string | null;
  store_name: string | null;
  total_amount: number | null;
  payment_method: string | null;
  is_finalized_parent: boolean;
  journal_entry: JournalEntry | null;
};
```

`journal_entry` が `null` の場合でも、従来の `purchased_at`、`store_name`、`total_amount`、`payment_method` は利用できる。

### 10.2 会計出力時の推奨処理

会計仕訳として出力する処理では、以下の順で扱う。

1. `final_receipt.journal_entry` が存在する場合は、それを正とする。
2. `final_receipt.journal_entry` が `null` の場合は、旧形式データとして扱う。
3. 旧形式データを会計出力したい場合は、利用者側で旧フィールドから暫定分類するか、`PUT /api/images/{image_id}/finalize` で同じ確定値を再送してサーバ側に `journal_entry` を生成させる。
4. `ocr_receipt_info.journal_entry` はOCR候補値であり、確定値ではない。会計上の確定データとして扱う場合は `final_receipt` を優先する。

### 10.3 直接Firestore/SQLiteを読む場合

APIを介さず保存データを直接読む処理では、以下の互換処理を必ず行う。

- `final_receipt` 自体が `null` の可能性を許容する。
- `final_receipt.journal_entry` が存在しない可能性を許容する。
- `ocr_result.receipt_info.journal_entry` が存在しない可能性を許容する。
- `is_finalized_parent` が存在しない旧データでは `false` とみなす。
- 金額は円の整数として扱い、税込前提で扱う。

### 10.4 書き込み互換性

既存クライアントは、確定送信APIに従来どおり以下4項目だけを送ってよい。

```json
{
  "purchased_at": "2026-05-03T10:00:00+09:00",
  "store_name": "Store A",
  "total_amount": 1200,
  "payment_method": "cash"
}
```

この場合、新しいサーバは `journal_entry` を自動生成して保存する。`total_amount` が `null` の場合など、自動生成できない条件では `journal_entry` は `null` になる。

### 10.5 既存データの自動移行について

旧形式で保存済みの `final_receipt` は、読み込み時に自動で `journal_entry` を生成して書き戻すことはしない。

旧形式データに `journal_entry` を持たせたい場合は、次のいずれかの運用を行う。

- 利用者側で旧フィールドから暫定仕訳を作成する。
- `PUT /api/images/{image_id}/finalize` で既存の確定値を再送し、サーバ側の自動生成結果を保存する。
- 管理用の一括移行処理を別途用意する。

## 11. 利用上の注意

- `payment_method` は決済手段の原文に近い補足情報として保持する。会計上の貸方科目は `journal_entry.credit_lines` を参照する。
- `ocr_receipt_info` はOCR候補であり、ユーザー確定値ではない。確定送信済み画像では `final_receipt` を優先する。
- `GET /api/images/{image_id}` は詳細メタデータのみを返し、`ocr_receipt_info` と `final_receipt` を返さない。仕訳情報を取得する場合は一覧APIまたは差分APIを使用する。
- 新形式でも `journal_entry` は常に存在するとは限らない。利用者側の型定義では必ず `null` を許容する。
- 明示的に `journal_entry` を送信する場合、借方合計と貸方合計が一致するように送信することを推奨する。現時点のAPIは入力値を受け取り保存するため、利用者側でも整合性検証を行う。
