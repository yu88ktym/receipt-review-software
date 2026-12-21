# アーキテクチャ設計ドキュメント

## 0. 実行コマンド

依存関係のインストール:

```bash
uv sync
```

アプリ起動（既定ではローカルAPIを子プロセスで起動して接続する）:

```bash
PYTHONPATH=src uv run python src/app/main.py
```

テスト実行:

```bash
QT_QPA_PLATFORM=offscreen uv run pytest -q
```

- 画面だけを確認する場合は `USE_MOCK=true`、手動で起動したローカルAPIへ接続する場合は `RECEIPT_LOCAL_API_MODE=external` を設定する。
- ポートは `RECEIPT_LOCAL_PORT`（既定 `8001`、接続先は常に `127.0.0.1`）。
- `src/app/.env` からは `USE_MOCK` / `RECEIPT_LOCAL_PORT` / `RECEIPT_LOCAL_API_MODE` だけを読む。クラウドの URL・APIキーはローカルAPI側の設定とし、GUI は保持しない。

## 0-1. API仕様追従メモ

- ルートとHTTPメソッドは `app/api/routes.py`（`ApiRoutes`）に集約する。例: `GET /api/meta`、`PATCH /api/images/{image_id}/manual-quality`（`204`、本文なし）。
- 一覧は `GET /api/images` に `page,page_size,q,status,quality_level,exclude_dup,since,until,sort` を渡し、`total` で画面のページングを行う。全件が必要な処理（CSV・詳細の再取得）は全ページを順に取得する。
- ETag は検索条件・ページごとに保持する。`304` は前回のキャッシュを再利用し、`200` の空一覧はキャッシュを空にする。
- 通信は `requests` のタイムアウト付きで行い、通信失敗は空一覧として扱わずエラーとして表示する。
- 再OCRは詳細パネルから `POST /api/images/{image_id}/ocr:reprocess` を実行する。
- 確定送信・遡及修正は `journal_entry` を含む `ReceiptInfo` 形式を送信する。`journal_entry` がない旧データは `null` を許容する。
- `GET /api/images/{image_id}` は `ocr_receipt_info` と `final_receipt` を返さないため、詳細パネルの再描画は一覧APIまたは差分API相当の `ImageSummary` データを使う。
- アップロードは JPEG / PNG / PDF を明示的に扱い、ファイル名の拡張子と MIME の対応は `app/api/upload_media.py` で管理する。

## 1. パッケージ構成・クラス図（ハイブリッド）

### 1-1. 全体パッケージ図

```text
src/app/
  main.py                    # QApplication、設定読込、ローカルAPIの起動・終了処理
  entrypoints/main_window.py # 画面・タブ・シグナルの接続、ローカルAPI接続状態の表示
  shared/
    ui/                      # 共通Widget（タイル表示）・画像ビューア・フォーマッタ・TaskRunner
    config/                  # テーマ・ステータス色・接続設定・利用者データの保存先・設定の読み書き
    models/                  # ImageMeta・ReceiptInfo・JournalEntry などの共通型と定数
  api/
    client.py                # ローカルAPIへのHTTP通信（ApiClient）
    routes.py                # ローカルAPIの公開契約（ApiRoutes）
    listing.py               # 一覧の検索条件（ListQuery）とページ（ListPage）
    errors.py                # 通信エラーと表示用メッセージ
    upload_media.py          # アップロード可能な拡張子と MIME
    mocks/                   # UI確認・テスト用のモック
  features/
    receipts/                # 一覧・検索サイドバー・詳細パネル・一覧キャッシュ（ReceiptsService）
    finalization/            # 確定値編集タブ・仕訳フォーム・確定送信（FinalizationService）
    quality/                 # 品質一覧・手動品質更新（QualityService）
    duplicates/              # 重複設定・解除・親子逆転（DuplicatesService）
    ingest/                  # アップロード・送信履歴（UploadHistory, SQLite）
    autocomplete/            # 店名・支払方法の候補（AutocompleteStore, JSON）
    export/                  # CSV作成（ExportService）
    settings/                # 設定画面・旧データの移行（LegacyDataMigrator）
  runtime/
    local_api.py             # ローカルAPI子プロセスの起動・識別確認・停止（LocalApiManager）
src/local_api/               # ローカルAPI本体（利用者が実装）。接続契約は README.md
```

```mermaid
graph TD
    classDef entry fill:#4CAF50,color:#fff,stroke:#388E3C
    classDef shared fill:#2196F3,color:#fff,stroke:#1565C0
    classDef feature fill:#FF9800,color:#fff,stroke:#E65100
    classDef api fill:#9C27B0,color:#fff,stroke:#6A1B9A
    classDef runtime fill:#795548,color:#fff,stroke:#4E342E
    classDef external fill:#607D8B,color:#fff,stroke:#37474F

    subgraph app["src/app（GUI）"]
        MAIN["main.py"]:::entry
        MW["entrypoints/main_window.py\n(MainWindow)"]:::entry
        FEAT["features/*\n(画面 + service)"]:::feature
        API["api/\n(ApiClient, ApiRoutes, mocks)"]:::api
        RT["runtime/local_api.py\n(LocalApiManager)"]:::runtime
        SHARED["shared/\n(ui, config, models)"]:::shared
    end

    LOCAL["src/local_api\n(利用者が実装するローカルAPI)"]:::external
    CLOUD["クラウド receipt_api"]:::external

    MAIN --> MW
    MAIN --> RT
    MW --> FEAT
    MW --> RT
    FEAT --> API
    FEAT --> SHARED
    API --> SHARED
    RT -. "子プロセス起動・GET /health" .-> LOCAL
    API -- "HTTP 127.0.0.1:8001" --> LOCAL
    LOCAL -- "HTTP + X-API-Key" --> CLOUD
```

依存の向き:

- 画面（`*_tab.py`, `detail_panel.py` など）は表示・入力と結果の反映だけを行い、通信・キャッシュ・CSV生成・正規化は同じ機能フォルダの `service.py` などが担当する。画面から直接HTTPを呼ばない。
- 通信は `shared/ui/tasks.py` の `TaskRunner` でバックグラウンド実行し、GUIスレッドで通信を待たない。
- `MainWindow` は機能同士のシグナル接続と、ローカルAPIの接続状態の表示に限定する。
- `src/app` は `local_api` / `receipt_api` / `receipt_review_console` / `streamlit` を import しない。`src/local_api` は `app` を import しない（`tests/test_package_boundaries.py` で確認）。
- 旧 import 互換として `app/api/mock_client.py`・`app/api/mock_data.py` は `app/api/mocks/` を再エクスポートするだけの薄いモジュールとして残す。

### 1-2. UIクラス詳細図

```mermaid
classDiagram
    direction TB

    class MainWindow {
        +QTabWidget tabs
        +Sidebar sidebar
        +DetailPanel detail_panel
        +QLabel connection_label
        +QPushButton reconnect_btn
        -LocalApiManager|None _local_api
        -TaskRunner _runner
        +start() None
        +connect_local_api() None
        +load_initial_data() None
        +shutdown() None
    }

    class LocalApiManager {
        +base_url str
        +owns_running_process bool
        +ensure_running() HealthStatus|None
        +stop() bool
    }

    class TabList {
        +Signal detail_requested
        +load_data() None
    }
    class ReceiptsService {
        +fetch_page(filters, page) ReceiptPage
        +fetch_all(filters) list~ImageMeta~
    }
    class TabFinalEdit
    class FinalizationService
    class TabQuality
    class QualityService
    class TabDups
    class DuplicatesService
    class TabUpload
    class IngestService
    class UploadHistory
    class TabAutocomplete
    class AutocompleteStore
    class TabExportCsv
    class ExportService
    class TabSettings
    class LegacyDataMigrator
    class ApiClient

    MainWindow --> LocalApiManager
    MainWindow --> TabList
    MainWindow --> TabFinalEdit
    MainWindow --> TabQuality
    MainWindow --> TabDups
    MainWindow --> TabUpload
    MainWindow --> TabAutocomplete
    MainWindow --> TabExportCsv
    MainWindow --> TabSettings
    TabList --> ReceiptsService
    TabFinalEdit --> FinalizationService
    TabQuality --> QualityService
    TabDups --> DuplicatesService
    TabUpload --> IngestService
    IngestService --> UploadHistory
    TabAutocomplete --> AutocompleteStore
    TabExportCsv --> ExportService
    TabSettings --> LegacyDataMigrator
    ReceiptsService --> ApiClient
    FinalizationService --> ApiClient
    QualityService --> ApiClient
    DuplicatesService --> ApiClient
    IngestService --> ApiClient
    ExportService --> ReceiptsService
```

---

## 2. 各パッケージ・クラスの責務解説

| パッケージ | 責務 |
|------------|------|
| `main.py` | `QApplication` の初期化、スタイル適用、接続設定の読込（不正値はエラー表示して終了）、ローカルAPI管理の生成、`aboutToQuit`・`atexit`・SIGINT/SIGTERM での終了処理。 |
| `entrypoints/main_window.py` | 左サイドバー・中央タブ・右詳細パネルの配置とシグナル接続。ローカルAPIの起動確認をバックグラウンドで行い、成功後に一覧を読み込む。失敗時は理由と「再接続」ボタンを表示し、モックやクラウドへ切り替えない。終了時は処理中の操作の完了を待ち、自分が起動した子プロセスだけを停止する。 |
| `api/client.py` | `ApiClient`。ローカルAPIへのHTTP通信（タイムアウト付き、環境のプロキシ設定を使わない）。検索条件・ページごとの ETag、`304` と `200` 空一覧の区別、`204` の成功扱い。 |
| `api/routes.py` | `ApiRoutes`。GUI が使うルートとHTTPメソッドの一覧（ローカルAPIの公開契約）。 |
| `api/mocks/` | `MockApiClient` とダミーデータ。`USE_MOCK=true` とテストで使う。手動品質の意味（True = 問題あり）は実APIに合わせる。 |
| `features/receipts/` | 一覧タブ（サーバー側ページング、`total` 表示、取得前は「未取得」）、検索サイドバー、詳細パネル、`ReceiptsService`（一覧キャッシュ・全ページ取得・詳細再取得）。 |
| `features/finalization/` | 確定値編集タブ（`TabFinalEdit`）、仕訳フォーム、確定送信と自動補完候補の記録。 |
| `features/quality/` | 品質タブ。一覧APIから対象を取得し、`is_receipt` / `is_text_legible` を手動品質APIへ送って成功後に再取得する。 |
| `features/duplicates/` | 重複設定・解除・親子逆転。 |
| `features/ingest/` | アップロード（JPEG/PNG/PDF）、受付番号・結果の送信履歴（利用者データ領域の SQLite）。再送は表示のみで、実行本体は未実装。 |
| `features/autocomplete/` | 店名・支払方法の候補と正規化マッピング（利用者データ領域の `autocomplete.json`）。Streamlit 版の形式も読み込める。 |
| `features/export/` | `FINAL_UPDATED`・重複除外・全ページの一覧データから CSV（BOM付きUTF-8、カンマ・改行・引用符をエスケープ）を作成する。 |
| `features/settings/` | 設定画面（UI・通信・罫線・カラム幅・ステータス色、ローカルAPIの起動方法とポート）と旧データの移行（バックアップ後に取り込み、移行元は変更しない）。 |
| `runtime/local_api.py` | `LocalApiManager`。下記「ローカルAPIの起動と停止」を参照。 |
| `shared/config/` | テーマ・ステータス色、接続設定（`ConnectionConfig`）、利用者データの保存先（`paths.py`、`RECEIPT_REVIEW_DATA_DIR` で変更可）、設定の読み書き。 |
| `shared/ui/` | `TaskRunner`（バックグラウンド実行）、画像ビューア、タイル表示、表示用フォーマッタ。 |
| `shared/models/` | API の型（`ImageMeta`, `ReceiptInfo`, `JournalEntry` など）と定数。 |

### ローカルAPIの起動と停止（`runtime/local_api.py`）

| モード | 動作 |
|--------|------|
| `managed`（既定） | 指定ポートが空いていることを確認し（使用中なら別プロセスとみなして接続しない）、`uvicorn local_api.main:app` を子プロセスで起動する。`GET /health` が `{"ok": true, "service": "receipt-local-api"}` を返すまで待つ。識別が違う・時間切れ・子プロセス終了の場合は子プロセスを止めてエラーにする。本体（`src/local_api/main.py`）が無い場合は起動せず「未実装」エラーにする。 |
| `external` | 手動で起動したローカルAPIの `/health` を確認し、識別が一致する場合だけ接続する。停止はしない。自習で `8001` に手動起動する場合はこのモードにするか、GUI を終了してから起動する。 |
| `mock` | 管理しない（通信しない）。 |

`/health` はクラウドへの接続を待たずに返す契約（合意済み）。1回の確認は1秒で打ち切り、時間切れが続いた場合はその旨をエラーに含める。起動した子プロセスが `/health` に `404` を返す場合は、待たずに止めて「未実装」エラーにする。

停止時は自分が起動した子プロセスだけを `terminate` → 待機 → `kill` の順で止める。起動待ちの間に画面を閉じた場合は、待機を打ち切って子プロセスを止める。子プロセスの出力は利用者データ領域の `logs/local_api.log` に保存する。

### 外部ライブラリ

| ライブラリ | バージョン | 用途 |
|------------|-----------|------|
| **PySide6** | ≥6.11 | GUIウィジェット・シグナル・スロット・スレッドプール。 |
| **requests** | ≥2.33 | ローカルAPIとのHTTP通信。 |
| **python-dotenv** | ≥1.2 | `src/app/.env` から GUI 用の接続設定を読み込む。 |
| **PyInstaller** | ≥6.19 | 実行ファイルへのパッケージング（開発依存）。 |

Streamlit は通常のGUI配布物に含めない。ローカルAPIが使う FastAPI / uvicorn は、ローカルAPI本体の実装時に追加する。

---

## 3. GUIウィジェット間連携シーケンス図

### 3-1. 詳細パネル表示フロー（一覧タブから）

```mermaid
sequenceDiagram
    actor User as ユーザー
    participant TL as TabList
    participant MW as MainWindow
    participant DP as DetailPanel

    User->>TL: 「詳細」ボタンをクリック
    TL->>TL: _on_detail(row_data)
    TL-->>MW: detail_requested シグナル送出(data: dict)
    MW->>DP: load(data)
    DP->>DP: fields[key].setText(value) × n
    MW->>DP: setVisible(True)
    DP-->>User: 詳細パネルが表示される

    User->>DP: 「× 閉じる」をクリック
    DP-->>MW: closed シグナル送出
    MW->>DP: setVisible(False)
    DP-->>User: 詳細パネルが非表示になる
```

### 3-2. テーブルヘッダーソートフロー

```mermaid
sequenceDiagram
    actor User as ユーザー
    participant Header as QHeaderView
    participant Table as QTableWidget
    participant Items as QTableWidgetItem群

    User->>Header: 列ヘッダーをクリック
    Header->>Table: sectionClicked シグナル（Qt内部）
    Table->>Table: sortItems(column, order)
    Table->>Items: 列の QTableWidgetItem 値を比較・並べ替え
    Table-->>Header: ソートインジケータ（▲/▼）を更新
    Table-->>User: テーブル行が並び替えられて表示される

    note over Table,Items: setCellWidget() で配置したボタンは\nQTableWidgetItemを持たないため\nソート時に行移動しない（仕様）
```

### 3-3. ステータス色設定フロー（設定タブ）

```mermaid
sequenceDiagram
    actor User as ユーザー
    participant TS as TabSettings
    participant Dialog as QColorDialog
    participant SC as status_colors.py

    User->>TS: ステータス色ボタンをクリック
    TS->>TS: _pick_status_color(status)
    TS->>Dialog: QColorDialog.getColor(current_color)
    Dialog-->>User: カラーピッカーが表示される
    User->>Dialog: 色を選択してOKをクリック
    Dialog-->>TS: QColor（選択色）を返す
    TS->>TS: _status_colors[status] = new_color
    TS->>TS: _update_status_color_btn(status)
    TS-->>User: ボタン背景色が更新される

    note over TS,SC: 「保存」で利用者データ領域の settings.json に保存し、\nsettings_saved シグナルで各テーブルへ色を反映する。
```

### 3-4. 確定値編集フロー（確定値編集タブ）

```mermaid
sequenceDiagram
    actor User as ユーザー
    participant TFE as TabFinalEdit
    participant Table as QTableWidget
    participant Form as 編集フォーム

    User->>Table: テーブル行をクリック / 「選択」ボタンをクリック
    Table-->>TFE: itemSelectionChanged シグナル
    TFE->>TFE: _on_selection_changed()
    TFE->>Form: edit_purchase_date.setDate(...)
    TFE->>Form: edit_total.setText(...)
    TFE->>Form: edit_store.setText(...)
    TFE->>Form: edit_payment.setText(...)
    Form-->>User: フォームに選択行の値が転記される

    User->>Form: 値を編集して「確定」ボタンをクリック
    TFE->>TFE: FinalizationService で確定値を送信（TaskRunner でバックグラウンド実行）
    TFE-->>User: 成功後に一覧を再取得し、結果を表示する
```

### 3-5. 品質確認展開フロー（品質確認タブ）

```mermaid
sequenceDiagram
    actor User as ユーザー
    participant TQ as TabQuality
    participant Table as QTableWidget
    participant QAGroup as qa_group (QGroupBox)

    User->>Table: 「品質確認」ボタンをクリック
    Table-->>TQ: clicked シグナル (row index)
    TQ->>TQ: _toggle_qa(row)

    alt 同じ行を再クリック
        TQ->>QAGroup: setVisible(False)
        TQ->>TQ: _expanded_row = None
        QAGroup-->>User: 品質確認パネルが折りたたまれる
    else 別の行または初回
        TQ->>QAGroup: setVisible(True)
        TQ->>TQ: _expanded_row = row
        QAGroup-->>User: 品質確認パネルが展開される
    end
```

### 3-6. ローカルAPIの起動・接続フロー（起動時）

```mermaid
sequenceDiagram
    actor User as ユーザー
    participant MW as MainWindow
    participant TR as TaskRunner
    participant LM as LocalApiManager
    participant API as ローカルAPI（子プロセス）

    MW->>TR: ensure_running をバックグラウンドで実行
    TR->>LM: ensure_running()
    LM->>LM: ポートが空いているか確認
    alt ポート使用中 / 本体が未実装
        LM-->>MW: エラー（接続しない）
        MW-->>User: 理由と「再接続」ボタンを表示
    else 起動できる
        LM->>API: 子プロセスを起動
        loop /health が識別を返すまで
            LM->>API: GET /health
        end
        LM-->>MW: 接続成功
        MW->>MW: load_initial_data()
        MW-->>User: 一覧を表示
    end

    User->>MW: 画面を閉じる
    MW->>TR: 処理中の操作の完了を待つ
    MW->>LM: stop()（自分が起動した子プロセスのみ）
```
