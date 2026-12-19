"""Streamlit から移した機能（品質・自動補完・CSV・送信履歴・設定移行）のテスト。"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.api.mocks import MockApiClient
from app.features.autocomplete.autocomplete_tab import TabAutocomplete
from app.features.autocomplete.store import (
    PAYMENT_METHOD,
    STORE_NAME,
    AutocompleteFormatError,
    AutocompleteStore,
)
from app.features.export.export_tab import TabExportCsv
from app.features.export.service import (
    CSV_HEADERS,
    ExportService,
    build_rows,
    to_csv_bytes,
)
from app.features.finalization.service import FinalizationService
from app.features.ingest.history import (
    STATUS_DEDUP,
    STATUS_FAILED,
    STATUS_SUCCESS,
    UploadHistory,
)
from app.features.ingest.service import IngestService, UploadOutcome
from app.features.ingest.upload_tab import TabUpload
from app.features.quality.quality_tab import TabQuality
from app.features.quality.service import QualityService
from app.features.receipts.service import ReceiptsService
from app.features.settings.migration import (
    LegacyDataMigrator,
    MigrationSources,
    console_settings_to_gui,
)
from app.shared.config import settings_io
from app.shared.config.paths import user_data_dir
from app.shared.ui.tasks import ImmediateTaskRunner


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _image(image_id: str, *, status: str = "OCR_DONE", created_at: str = "2024-01-01T00:00:00+09:00",
           quality_level: str = "NO_PROBLEM", duplicate_of: str | None = None, final: dict | None = None) -> dict:
    return {
        "image_id": image_id,
        "upload_id": f"UP-{image_id}",
        "created_at": created_at,
        "updated_at": created_at,
        "status": status,
        "quality_level": quality_level,
        "duplicate_of": duplicate_of,
        "final_receipt": final,
        "ocr_receipt_info": {"store_name": "OCRの店名", "total_amount": 1},
    }


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# -----------------------------------------------------------------------
# 保存先
# -----------------------------------------------------------------------

def test_user_data_dir_is_per_user_and_overridable(tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert user_data_dir({"RECEIPT_REVIEW_DATA_DIR": str(tmp_path / "x")}) == tmp_path / "x"
    assert user_data_dir({}, platform="linux", home=home) == home / ".local/share/receipt-review-software"
    assert user_data_dir({"XDG_DATA_HOME": str(tmp_path / "xdg")}, platform="linux", home=home) == (
        tmp_path / "xdg/receipt-review-software"
    )
    assert user_data_dir({"APPDATA": str(tmp_path / "roaming")}, platform="win32", home=home) == (
        tmp_path / "roaming/receipt-review-software"
    )
    assert user_data_dir({}, platform="darwin", home=home) == (
        home / "Library/Application Support/receipt-review-software"
    )


def test_settings_are_saved_in_user_data_dir_not_next_to_the_program(_isolated_user_data: Path) -> None:
    settings_io.save_settings({"page_size": 30})
    assert (_isolated_user_data / "settings.json").is_file()
    assert settings_io.load_settings() == {"page_size": 30}
    assert settings_io.settings_path() != settings_io.LEGACY_SETTINGS_PATH


# -----------------------------------------------------------------------
# 自動補完
# -----------------------------------------------------------------------

def test_autocomplete_store_candidates_remember_and_persist(tmp_path: Path) -> None:
    path = tmp_path / "autocomplete.json"
    store = AutocompleteStore(path)
    store.add_mapping(STORE_NAME, "コンビニＡ", "コンビニA")
    store.remember(store_name="コンビニA", payment_method="現金")  # 正規化後の値は追加しない
    store.remember(store_name="  スーパーB ", payment_method="")

    assert store.store_names() == ["コンビニA", "スーパーB"]
    assert store.payment_methods() == ["現金"]
    assert store.normalize(STORE_NAME, "コンビニＡ") == "コンビニA"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "store_name": {"コンビニＡ": "コンビニA", "スーパーB": "スーパーB"},
        "payment_method": {"現金": "現金"},
    }
    reopened = AutocompleteStore(path)
    assert reopened.remove_mapping(STORE_NAME, "スーパーB") is True
    assert AutocompleteStore(path).store_names() == ["コンビニA"]


def test_autocomplete_merge_does_not_overwrite_and_rejects_bad_files(tmp_path: Path) -> None:
    store = AutocompleteStore(tmp_path / "a.json")
    store.add_mapping(PAYMENT_METHOD, "カード", "クレジット")
    added = store.merge({"payment_method": {"カード": "別の値", "Suica": "電子マネー"}, "store_name": {}})
    assert added == 1
    assert store.mappings(PAYMENT_METHOD) == {"カード": "クレジット", "Suica": "電子マネー"}

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"store_name": ["not", "a", "map"]}), encoding="utf-8")
    with pytest.raises(AutocompleteFormatError):
        AutocompleteStore(bad).store_names()


def test_finalization_keeps_success_when_candidate_file_is_broken(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("[]", encoding="utf-8")
    client = MockApiClient()
    service = FinalizationService(client, candidates=AutocompleteStore(bad))
    result = service.submit("R-0002", "OCR_DONE", {"store_name": "新しい店", "total_amount": 100})
    assert result


def test_autocomplete_tab_edits_store_and_notifies(qapp, tmp_path: Path) -> None:
    store = AutocompleteStore(tmp_path / "a.json")
    tab = TabAutocomplete(store=store)
    changed: list[bool] = []
    tab.changed.connect(lambda: changed.append(True))

    section = tab.section(STORE_NAME)
    section.variant_edit.setText("ｺﾝﾋﾞﾆ")
    section.normalized_edit.setText("コンビニ")
    section.add_btn.click()

    assert changed == [True]
    assert store.store_names() == ["コンビニ"]
    assert section.table.rowCount() == 1
    section.table.cellWidget(0, 2).click()
    assert store.store_names() == []
    assert changed == [True, True]


# -----------------------------------------------------------------------
# 送信履歴
# -----------------------------------------------------------------------

def _outcome(upload_id: str, **kwargs) -> UploadOutcome:
    return UploadOutcome(filename="a.jpg", upload_id=upload_id, **kwargs)


def test_upload_history_records_receipt_numbers_and_outcomes(tmp_path: Path) -> None:
    history = UploadHistory(tmp_path / "h.db", clock=lambda: "2024-05-01T10:00:00+09:00")
    assert history.record_sending("u1", "a.jpg") == 1
    assert history.record_sending("u2", "b.png") == 2
    assert history.record_sending("u3", "c.pdf") == 3
    history.record_outcome(_outcome("u1", ok=True, image_id="IMG-1"))
    history.record_outcome(_outcome("u2", ok=True, image_id="IMG-0", dedup_hit=True))
    history.record_outcome(_outcome("u3", ok=False, error="ローカルAPIに接続できません。"))

    entries = {e.upload_id: e for e in history.list_entries()}
    assert [e.receipt_no for e in history.list_entries()] == [3, 2, 1]
    assert entries["u1"].send_status == STATUS_SUCCESS and entries["u1"].image_id == "IMG-1"
    assert entries["u2"].send_status == STATUS_DEDUP
    assert entries["u3"].send_status == STATUS_FAILED
    assert entries["u3"].error == "ローカルAPIに接続できません。"
    assert entries["u3"].success_at is None


def test_ingest_service_records_history_and_survives_history_failure(tmp_path: Path) -> None:
    image = tmp_path / "r.jpg"
    image.write_bytes(b"\xff\xd8jpeg")
    history = UploadHistory(tmp_path / "h.db")
    outcome = IngestService(MockApiClient(), history=history, id_factory=lambda: "up-1").upload_file(str(image))
    assert outcome.ok and outcome.receipt_no == 1
    assert history.list_entries()[0].send_status == STATUS_SUCCESS

    class _BrokenHistory:
        def record_sending(self, upload_id, filename):
            raise sqlite3.OperationalError("database is locked")

        def record_outcome(self, outcome):
            raise AssertionError("not called after record_sending failed")

    outcome = IngestService(MockApiClient(), history=_BrokenHistory()).upload_file(str(image))
    assert outcome.ok
    assert outcome.history_error == "database is locked"


def test_upload_tab_shows_history_without_resend_controls(qapp, tmp_path: Path) -> None:
    history = UploadHistory(tmp_path / "h.db")
    history.record_sending("u1", "a.jpg")
    history.record_outcome(_outcome("u1", ok=False, error="[500] boom"))
    tab = TabUpload(ingest=IngestService(MockApiClient(), history=history), runner=ImmediateTaskRunner())
    tab.load_history()
    assert tab.history_table.rowCount() == 1
    row = [tab.history_table.item(0, c).text() for c in range(tab.history_table.columnCount())]
    assert row[0] == "1" and row[1] == "a.jpg" and row[3] == STATUS_FAILED and row[-1] == "[500] boom"
    assert not any("再送" in b.text() for b in tab.findChildren(type(tab.send_btn)))


def _make_console_upload_log(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE upload_log (
                x_upload_id TEXT PRIMARY KEY, receipt_no INTEGER NOT NULL, sent_at TEXT NOT NULL,
                send_status TEXT NOT NULL, image_id TEXT, success_at TEXT, next_retry_at TEXT,
                retry_count INTEGER NOT NULL DEFAULT 0, image_bytes BLOB
            );
            CREATE TABLE upload_seq (id INTEGER PRIMARY KEY AUTOINCREMENT);
            """
        )
        conn.execute(
            "INSERT INTO upload_log VALUES ('old-1', 7, '2024-01-01T00:00:00', '成功（完全重複）', 'IMG-7',"
            " '2024-01-01T00:00:01', NULL, 0, NULL)"
        )
        conn.execute(
            "INSERT INTO upload_log VALUES ('old-2', 8, '2024-01-02T00:00:00', '再送準備中', NULL, NULL,"
            " '2024-01-02T00:05:00', 2, X'FFD8')"
        )


def test_upload_history_imports_streamlit_db_without_touching_it(tmp_path: Path) -> None:
    source = tmp_path / "console/data/upload_log.db"
    _make_console_upload_log(source)
    before = _digest(source)
    history = UploadHistory(tmp_path / "h.db")

    assert history.import_from(source) == 2
    assert history.import_from(source) == 0  # 同じ受付IDは上書きしない
    assert _digest(source) == before

    retry = next(e for e in history.list_entries() if e.upload_id == "old-2")
    assert retry.is_retry_pending and retry.retry_count == 2 and retry.next_retry_at == "2024-01-02T00:05:00"
    # 取り込んだ受付番号の後から採番する
    assert history.record_sending("new", "n.jpg") == 9


# -----------------------------------------------------------------------
# CSV
# -----------------------------------------------------------------------

def test_csv_rows_use_final_values_only_and_sort_by_upload_time() -> None:
    items = [
        _image("B", status="FINAL_UPDATED", created_at="2024-02-01T00:00:00+09:00",
               final={"purchased_at": "2024-01-31", "total_amount": 1200, "store_name": "店B", "payment_method": None}),
        _image("A", status="FINAL_UPDATED", created_at="2024-01-01T00:00:00+09:00",
               final={"purchased_at": "2024-01-01", "total_amount": 0, "store_name": "店A", "payment_method": "現金"}),
        _image("C", status="FINAL_UPDATED_CHILD", duplicate_of="A", final={"store_name": "子"}),
        _image("D", status="OCR_DONE"),
    ]
    rows = build_rows(items)
    assert [r["receipt_id"] for r in rows] == ["A", "B"]
    assert rows[0]["total_amount"] == "0"
    assert rows[1]["payment_method"] == ""  # OCR の値で補わない


def test_csv_bytes_have_bom_header_and_escape_commas_newlines_quotes() -> None:
    rows = [{
        "receipt_id": "R-1", "upload_at": "2024-01-01T00:00:00+09:00", "purchase_date": "2024-01-01",
        "total_amount": "1000", "store_name": '店,"A"\n2号店', "payment_method": "現金", "status": "FINAL_UPDATED",
    }]
    data = to_csv_bytes(rows)
    assert data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8-sig")
    assert text.split("\r\n")[0] == ",".join(CSV_HEADERS)
    assert '"店,""A""\n2号店"' in text
    parsed = list(csv.DictReader(io.StringIO(text, newline="")))
    assert parsed[0]["store_name"] == '店,"A"\n2号店'

    empty = to_csv_bytes([])
    assert empty == ("\ufeff" + ",".join(CSV_HEADERS) + "\r\n").encode("utf-8")


def test_export_service_fetches_all_pages_with_final_and_exclude_dup() -> None:
    images = [
        _image(f"F{i:03d}", status="FINAL_UPDATED", created_at=f"2024-01-01T{i // 60:02d}:{i % 60:02d}:00+09:00",
               final={"store_name": f"店{i}", "total_amount": i})
        for i in range(130)
    ]
    images.append(_image("CHILD", status="FINAL_UPDATED", duplicate_of="F000", final={"store_name": "x"}))
    images.append(_image("OCR", status="OCR_DONE"))
    client = MockApiClient(images)

    rows = ExportService(ReceiptsService(client)).collect_rows()

    assert len(rows) == 130
    assert rows[0]["receipt_id"] == "F000" and rows[-1]["receipt_id"] == "F129"
    queries = [q for q, _etag in client.list_calls]
    assert [q.page for q in queries] == [1, 2]
    assert all(q.status == "FINAL_UPDATED" and q.exclude_dup for q in queries)


def test_export_tab_creates_and_saves_csv_and_blocks_save_after_failure(qapp, tmp_path: Path) -> None:
    client = MockApiClient()
    tab = TabExportCsv(export=ExportService(ReceiptsService(client)), runner=ImmediateTaskRunner())
    tab.create()
    assert tab.download_btn.isEnabled()
    assert tab.preview_table.rowCount() == 1  # モックの FINAL_UPDATED（重複でない）は R-0001 のみ
    out = tmp_path / "out.csv"
    assert tab.save_to(out)
    assert out.read_bytes().startswith(b"\xef\xbb\xbf")
    assert "R-0001" in out.read_bytes().decode("utf-8-sig")

    class _Failing:
        def collect_rows(self):
            raise ConnectionError("down")

    tab._export = _Failing()
    tab.create()
    assert not tab.download_btn.isEnabled()
    assert tab.preview_table.rowCount() == 0
    assert "作成できませんでした" in tab.status_label.text()


# -----------------------------------------------------------------------
# 品質
# -----------------------------------------------------------------------

def test_quality_service_sends_problem_flags_with_api_names(api_client, requests_mock) -> None:
    adapter = requests_mock.patch(
        "http://127.0.0.1:8001/api/images/R-1/manual-quality", status_code=204, content=b"",
    )
    QualityService(ReceiptsService(api_client), api_client).update("R-1", not_receipt=True, illegible=False)
    assert adapter.last_request.json() == {"is_receipt": True, "is_text_legible": False}


def test_mock_manual_quality_matches_real_api_rules() -> None:
    client = MockApiClient()
    client.update_manual_quality("R-0002", is_receipt=False, is_text_legible=False)
    assert client.get_image("R-0002")["quality_level"] == "NO_PROBLEM"
    client.update_manual_quality("R-0002", is_receipt=False, is_text_legible=True)
    assert client.get_image("R-0002")["quality_level"] == "LOW"
    with pytest.raises(Exception) as same:
        client.update_manual_quality("R-0002", is_receipt=False, is_text_legible=True)
    assert same.value.response.status_code == 400
    with pytest.raises(Exception) as final:
        client.update_manual_quality("R-0001", is_receipt=False, is_text_legible=False)
    assert final.value.response.json()["detail"]["code"] == "umq.already_finalized"


def test_quality_tab_lists_real_items_saves_and_refetches(qapp) -> None:
    client = MockApiClient()
    tab = TabQuality(quality=QualityService(ReceiptsService(client), client), runner=ImmediateTaskRunner())
    updated: list[str] = []
    tab.quality_updated.connect(updated.append)

    tab.load_data()
    assert tab.quality_level == "OCR_LOW"
    assert [tab.table.item(r, 0).text() for r in range(tab.table.rowCount())] == ["R-0002"]
    assert client.list_calls[-1][0].quality_level == "OCR_LOW"

    tab._toggle_qa("R-0002")
    assert not tab.qa_group.isHidden() and tab.qa_save_btn.isEnabled()
    tab.chk_illegible.setChecked(True)
    calls_before = len(client.list_calls)
    tab.qa_save_btn.click()

    assert updated == ["R-0002"]
    assert client.get_image("R-0002")["quality_level"] == "LOW"
    assert len(client.list_calls) == calls_before + 1  # 成功後に再取得
    assert tab.table.rowCount() == 0  # OCR_LOW から外れた
    assert "品質を更新しました" in tab.notice_label.text()

    tab.quality_filter.setCurrentText("すべて")
    tab._toggle_qa("R-0001")  # FINAL_UPDATED は変更不可
    assert not tab.qa_save_btn.isEnabled()

    tab._toggle_qa("R-0002")
    tab.chk_illegible.setChecked(True)  # 現在値と同じ → API が 400
    tab.qa_save_btn.click()
    assert "品質を更新できませんでした" in tab.qa_status_lbl.text()
    assert "[umq.invalid_update]" in tab.qa_status_lbl.text()


# -----------------------------------------------------------------------
# 旧データの移行
# -----------------------------------------------------------------------

def _make_console(root: Path) -> None:
    (root / "app").mkdir(parents=True)
    (root / "app/settings.json").write_text(json.dumps({
        "ui": {"initial_page_size": 5, "right_panel_width_pct": 23},
        "sync": {"changes_page_size": 200, "auto_interval_sec": 0},
    }), encoding="utf-8")
    (root / "app/autocomplete.json").write_text(json.dumps({
        "store_name": {"コンビニＡ": "コンビニA"},
        "payment_method": {"現金": "現金", "カード": "旧の値"},
    }, ensure_ascii=False), encoding="utf-8")
    _make_console_upload_log(root / "data/upload_log.db")


def test_migration_backs_up_then_imports_without_overwriting(tmp_path: Path, _isolated_user_data: Path) -> None:
    console = tmp_path / "receipt_review_console"
    _make_console(console)
    legacy_settings = tmp_path / "old_settings.json"
    legacy_settings.write_text(json.dumps({"page_size": 40, "grid_visible": False}), encoding="utf-8")
    sources = MigrationSources(legacy_settings=legacy_settings, console_dir=console)
    source_files = [legacy_settings, *(p for p in console.rglob("*") if p.is_file())]
    digests = {p: _digest(p) for p in source_files}

    settings_io.save_settings({"page_size": 25})
    store = AutocompleteStore()
    store.add_mapping(PAYMENT_METHOD, "カード", "クレジット")
    history = UploadHistory()
    migrator = LegacyDataMigrator(store, history, clock=lambda: datetime(2024, 5, 1, 12, 0, 0))

    report = migrator.migrate(sources)

    assert report.ok, report.summary()
    assert report.backup_dir == _isolated_user_data / "backup/20240501-120000"
    for name in ("gui_settings.json", "console/app/settings.json", "console/app/autocomplete.json",
                 "console/data/upload_log.db", "current/settings.json", "current/autocomplete.json"):
        assert (report.backup_dir / name).is_file(), name
    # 移行元は変更しない
    assert {p: _digest(p) for p in source_files} == digests
    # 既存の値は上書きせず、足りない項目だけ取り込む
    assert settings_io.load_settings() == {
        "page_size": 25, "grid_visible": False, "detail_panel_width_percent": 23,
        "diff_page_size": 200, "auto_interval": 0,
    }
    assert store.mappings(PAYMENT_METHOD) == {"カード": "クレジット", "現金": "現金"}
    assert store.store_names() == ["コンビニA"]
    assert {e.upload_id for e in history.list_entries()} == {"old-1", "old-2"}

    second = LegacyDataMigrator(store, history, clock=lambda: datetime(2024, 5, 1, 12, 0, 0)).migrate(sources)
    assert second.backup_dir == _isolated_user_data / "backup/20240501-120000-1"
    assert len(history.list_entries()) == 2


def test_migration_reports_missing_sources_and_partial_failures(tmp_path: Path) -> None:
    migrator = LegacyDataMigrator(AutocompleteStore(), UploadHistory())
    empty = migrator.migrate(MigrationSources(console_dir=tmp_path / "nothing"))
    assert not empty.ok and empty.backup_dir is None

    console = tmp_path / "console"
    _make_console(console)
    (console / "app/autocomplete.json").write_text("{broken", encoding="utf-8")
    report = migrator.migrate(MigrationSources(console_dir=console))
    by_name = {s.name: s for s in report.steps}
    assert not by_name["自動補完"].ok
    assert by_name["送信履歴"].ok and by_name["設定"].ok


def test_console_settings_mapping_ignores_out_of_range_values() -> None:
    assert console_settings_to_gui({"ui": {"initial_page_size": 0, "right_panel_width_pct": 90}}) == {}
    assert console_settings_to_gui({"ui": {"initial_page_size": True}}) == {}


# -----------------------------------------------------------------------
# MainWindow の配線
# -----------------------------------------------------------------------

def test_main_window_wires_migrated_features(qapp, tmp_path: Path) -> None:
    from app.entrypoints.main_window import MainWindow

    client = MockApiClient()
    store = AutocompleteStore(tmp_path / "a.json")
    history = UploadHistory(tmp_path / "h.db")
    window = MainWindow(api_client=client, runner=ImmediateTaskRunner(), autocomplete=store, history=history)
    try:
        window.start()
        assert window._tab_quality.table.rowCount() == 1

        # 自動補完タブでの登録 → 確定値編集の候補へ反映
        section = window._tab_autocomplete.section(STORE_NAME)
        section.variant_edit.setText("ﾐｾA")
        section.normalized_edit.setText("店A")
        section.add_btn.click()
        combo = window._tab_final_edit.store_suggest
        assert "店A" in [combo.itemText(i) for i in range(combo.count())]

        # 旧データ移行の完了 → 保存データを読み直す
        store.add_mapping(PAYMENT_METHOD, "ｹﾞﾝｷﾝ", "現金")
        history.record_sending("u1", "a.jpg")
        window._tab_settings.data_migrated.emit()
        assert window._tab_autocomplete.section(PAYMENT_METHOD).table.rowCount() == 1
        assert window._tab_upload.history_table.rowCount() == 1

        # 品質の更新 → 一覧も再取得する
        calls_before = len(client.list_calls)
        window._tab_quality._toggle_qa("R-0002")
        window._tab_quality.chk_not_receipt.setChecked(True)
        window._tab_quality.qa_save_btn.click()
        refetched = [q for q, _etag in client.list_calls[calls_before:]]
        assert any(q.quality_level is None for q in refetched)  # 一覧タブ
        assert any(q.quality_level == "OCR_LOW" for q in refetched)  # 品質タブ
    finally:
        window.shutdown()
        window.deleteLater()
