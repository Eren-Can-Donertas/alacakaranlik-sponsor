"""Arayüz regresyonları: not kalıcılığı (DB → yeniden açılış → Excel → yedek → geri yükleme), kaydedilmemiş
değişiklik koruması ve pencere ölçeklendirmesinde form alanlarının ezilmemesi. Ekransız Qt, yapay demo verisi."""
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

import openpyxl
import pytest
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication, QScrollArea

from sponsormail import compose, demo, institutions as im, service
from sponsormail.db import Database
from sponsormail.ui import main_window
from sponsormail.ui.common import Ctx

NOTE = "Test 001 — ığüşöç İĞÜŞÖÇ"


def _app():
    return QApplication.instance() or QApplication([])


def _pump(sec=0.25):
    end = time.time() + sec
    while time.time() < end:
        QApplication.processEvents()
        time.sleep(0.01)


def _open(paths):
    ctx = Ctx(paths, demo=True)
    compose.seed_templates(ctx.db)
    lock = service.AppLock(paths.lock_file)
    assert lock.acquire()
    w = main_window.MainWindow(ctx, lock)
    w.resize(1300, 820)
    w.show()
    QApplication.processEvents()
    return ctx, lock, w


def _close(ctx, lock, w):
    w.pages["queue"].shutdown()
    w._restored = True
    w.close()
    ctx.pool.waitForDone(5000)
    ctx.db.close()
    lock.release()


@pytest.fixture
def app_with_list(paths, tmp_path, ui_dialogs):
    _app()
    ctx, lock, w = _open(paths)
    ctx.db.set("profile", {"full_name": demo.DEMO_NAME, "ekip": "elektrik"})
    f = tmp_path / "liste.csv"
    f.write_text(demo.DEMO_CSV, encoding="utf-8")
    im.import_institutions(ctx.db, paths, f, im.guess_mapping(im.read_table(f)[0]), campaign="Demo",
                           only_assignee="Deniz")
    w.goto("institutions")
    QApplication.processEvents()
    yield ctx, lock, w, ui_dialogs
    if lock._fh is not None:
        _close(ctx, lock, w)


def _select_first(ip):
    ip.table.selectRow(0)
    QApplication.processEvents()
    return ip.current


def test_note_persists_db_reopen_excel_backup_restore(app_with_list, paths):
    ctx, lock, w, (shown, _state) = app_with_list
    ip = w.pages["institutions"]
    iid = _select_first(ip)
    ip.f_note.setPlainText(NOTE)
    assert ip.is_dirty()
    assert ip.save() is True and not ip.is_dirty()
    assert "Kaydedildi" in ip.saved_lbl.text()
    assert ctx.db.one("SELECT note FROM institutions WHERE id=?", (iid,))["note"] == NOTE       # 1) DB
    _close(ctx, lock, w)
    ctx2, lock2, w2 = _open(paths)                                                               # 2) yeniden açılış
    try:
        w2.goto("institutions")
        ip2 = w2.pages["institutions"]
        for r in range(ip2.table.rowCount()):
            if ip2.table.item(r, 0).data(256) == iid:
                ip2.table.selectRow(r)
        QApplication.processEvents()
        assert ip2.f_note.toPlainText() == NOTE
        x = im.export_status(ctx2.db, paths.exports / "durum.xlsx")                              # 3) Excel
        ws = openpyxl.load_workbook(x).active
        hdr = [c.value for c in ws[1]]
        assert len(hdr) == 25 and hdr[:3] == ["Şirket / kurum", "Kurumsal e-posta", "Görevli ekip üyesi"]
        notes = [r[hdr.index("Not")].value for r in ws.iter_rows(min_row=2)]
        assert NOTE in notes
        z = service.create_backup(paths)                                                         # 4) yedek
        with zipfile.ZipFile(z) as zz, tempfile.TemporaryDirectory() as td:
            (Path(td) / "y.sqlite3").write_bytes(zz.read(service.DB_NAME))
            c = sqlite3.connect(Path(td) / "y.sqlite3")
            assert c.execute("SELECT note FROM institutions WHERE id=?", (iid,)).fetchone() == (NOTE,)
            c.close()
        ctx2.db.x("UPDATE institutions SET note='başka' WHERE id=?", (iid,))
    finally:
        _close(ctx2, lock2, w2)
    service.restore_backup(paths, z, expect_mode="demo")                                          # 5) geri yükleme
    d = Database(paths.db)
    try:
        assert d.one("SELECT note FROM institutions WHERE id=?", (iid,))["note"] == NOTE
    finally:
        d.close()


@pytest.mark.parametrize("answer,expect_saved,expect_row_changed", [
    ("cancel", False, False), ("save", True, True), ("discard", False, True)])
def test_unsaved_note_is_not_lost_silently_on_row_change(app_with_list, answer, expect_saved, expect_row_changed):
    ctx, lock, w, (shown, state) = app_with_list
    ip = w.pages["institutions"]
    iid = _select_first(ip)
    old = ctx.db.one("SELECT note FROM institutions WHERE id=?", (iid,))["note"]
    ip.f_note.setPlainText("Test 002 yazıldı ama kaydedilmedi")
    state["unsaved"] = answer
    ip.table.selectRow(1)
    QApplication.processEvents()
    assert any(k == "ask_unsaved" for k, _ in shown)                 # kullanıcıya soruldu
    saved = ctx.db.one("SELECT note FROM institutions WHERE id=?", (iid,))["note"]
    assert saved == ("Test 002 yazıldı ama kaydedilmedi" if expect_saved else old)
    assert (ip.current != iid) == expect_row_changed
    if answer == "cancel":
        assert ip.f_note.toPlainText() == "Test 002 yazıldı ama kaydedilmedi"


def test_background_refresh_does_not_wipe_typing(app_with_list):
    ctx, lock, w, _ = app_with_list
    ip = w.pages["institutions"]
    iid = _select_first(ip)
    ip.f_note.setPlainText("Test 003 yazılıyor")
    ctx.db.x("UPDATE institutions SET updated_at='2030-01-01T00:00:00Z' WHERE id=?", (iid,))   # başka bir işlem
    ctx.data_changed.emit()
    _pump(0.4)
    assert ip.f_note.toPlainText() == "Test 003 yazılıyor" and ip.is_dirty()
    assert ip.save()
    assert ctx.db.one("SELECT note FROM institutions WHERE id=?", (iid,))["note"] == "Test 003 yazılıyor"


def test_draft_edits_are_guarded_too(app_with_list):
    ctx, lock, w, (shown, state) = app_with_list
    ids = [r["id"] for r in ctx.db.q("SELECT id FROM institutions WHERE email LIKE '%.example' LIMIT 2")]
    for i in ids:
        compose.create_draft(ctx.db, i)
    w.goto("drafts")
    dp = w.pages["drafts"]
    dp.table.selectRow(0)
    QApplication.processEvents()
    did = dp.current
    dp.e_body.setPlainText(dp.e_body.toPlainText() + "\nKaydedilmemiş cümle.")
    state["unsaved"] = "cancel"
    dp.table.selectRow(1)
    QApplication.processEvents()
    assert dp.current == did and "Kaydedilmemiş cümle." in dp.e_body.toPlainText()


def test_save_failure_is_reported(app_with_list):
    ctx, lock, w, (shown, _state) = app_with_list
    ip = w.pages["institutions"]
    _select_first(ip)
    ip.f_pledge.setText("abc")
    assert ip.save() is False
    assert any(k == "warn" and "Kaydedilmedi" in a[0] for k, a in shown)


def _layout_problems(container):
    items = []

    def walk(l):
        for k in range(l.count()):
            it = l.itemAt(k)
            if it.widget() is not None and it.widget().isVisible():
                items.append(it.widget())
            elif it.layout() is not None:
                walk(it.layout())
    walk(container.layout())
    crushed = [type(x).__name__ for x in items if x.height() + 1 < x.minimumSizeHint().height()]
    overlaps = 0
    for a in range(len(items)):
        ra = QRect(items[a].mapTo(container, items[a].rect().topLeft()), items[a].size())
        for b in range(a + 1, len(items)):
            rb = QRect(items[b].mapTo(container, items[b].rect().topLeft()), items[b].size())
            if ra.intersects(rb) and not (items[a].isAncestorOf(items[b]) or items[b].isAncestorOf(items[a])):
                overlaps += 1
    return crushed, overlaps


SIZES = [(w, h, s) for w, h in ((1280, 720), (1366, 768), (1920, 1080), (2560, 1440)) for s in (1.0, 1.25, 1.5, 2.0)]


@pytest.mark.parametrize("W,H,scale", SIZES, ids=[f"{w}x{h}@{int(s * 100)}%" for w, h, s in SIZES])
def test_detail_panel_not_crushed_at_resolution_and_dpi(app_with_list, W, H, scale):
    """Windows ölçek ayarı, mantıksal pencere boyutuyla taklit edilir (görev çubuğu ~48 mantıksal piksel)."""
    ctx, lock, w, _ = app_with_list
    aw, ah = int(W / scale), int(H / scale) - 48
    w.resize(aw, ah)
    QApplication.processEvents()
    assert w.width() <= aw and w.height() <= ah, "pencere ekrana sığmıyor"
    ip = w.pages["institutions"]
    _select_first(ip)
    QApplication.processEvents()
    panel = ip.f_note.parentWidget()
    crushed, overlaps = _layout_problems(panel)
    assert crushed == [] and overlaps == 0
    side = next(p for p in ip.findChildren(QScrollArea) if p.widget() is panel)
    assert side.viewport().width() + 2 >= panel.minimumSizeHint().width() or \
        side.horizontalScrollBar().isVisible()                       # içerik kesilmiyor (gerekirse kaydırılır)
    side.ensureWidgetVisible(ip.save_btn)
    w.stack.currentWidget().ensureWidgetVisible(ip.save_btn)
    QApplication.processEvents()
    assert not ip.save_btn.visibleRegion().isEmpty()                 # Kaydet her boyutta erişilebilir
    w.goto("drafts")
    QApplication.processEvents()
    dp = w.pages["drafts"]
    assert dp.e_body.height() >= dp.e_body.minimumHeight()


def test_close_with_unsaved_changes_asks(app_with_list):
    ctx, lock, w, (shown, state) = app_with_list
    ip = w.pages["institutions"]
    _select_first(ip)
    ip.f_note.setPlainText("kapatmadan önce")
    state["unsaved"] = "cancel"
    w.close()
    QApplication.processEvents()
    assert w.isVisible() and any(k == "ask_unsaved" for k, _ in shown)
