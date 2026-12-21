"""Arayüz duman testi: demo liste → taslak → onay → sahte SMTP → sahte yanıt → takip (ekransız Qt)."""
import time

import pytest
from PySide6.QtWidgets import QApplication

from sponsormail import compose, demo, institutions as im, sendqueue as sq, service
from sponsormail.ui import common, drafts_page, institutions_page, main_window, queue_page, replies_page, settings_page
from sponsormail.ui.common import Ctx


@pytest.fixture
def win(paths, tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    shown = []
    for mod in (common, drafts_page, institutions_page, main_window, queue_page, replies_page, settings_page):
        for name, ret in (("show_text", True), ("info", None), ("warn", None), ("confirm", True)):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, lambda *a, _n=name, _r=ret, **k: (shown.append((_n, a[1:])), _r)[1])
    ctx = Ctx(paths, demo=True)
    compose.seed_templates(ctx.db)
    ctx.db.set("limits", {"interval_sec": 0, "per_hour": 1000, "per_day": 1000, "max_attempts": 3})
    ctx.db.set("profile", {"full_name": demo.DEMO_NAME, "ekip": "elektrik"})
    f = tmp_path / "liste.csv"
    f.write_text(demo.DEMO_CSV, encoding="utf-8")
    im.import_institutions(ctx.db, paths, f, im.guess_mapping(im.read_table(f)[0]), campaign="Demo")
    lock = service.AppLock(paths.lock_file)
    assert lock.acquire()
    w = main_window.MainWindow(ctx, lock)
    w.shown = shown
    w.show()
    app.processEvents()
    yield w
    w.pages["queue"].shutdown()
    ctx.pool.waitForDone(5000)
    lock.release()


def pump(cond, timeout=15):
    app = QApplication.instance()
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_vertical_flow_in_ui(win):
    db, pages = win.ctx.db, win.pages
    for key, _ in win.NAV:                      # bütün ekranlar açılıp yenilenebiliyor
        win.goto(key)
        QApplication.processEvents()
    win.goto("institutions")
    ip = pages["institutions"]
    assert ip.table.rowCount() == 11            # varsayılan liste: eski temas, "yazma" diyen ve başkasına atanan ayrılmış
    ip.table.selectAll()
    ip.make_drafts("first")
    n_drafts = db.one("SELECT COUNT(*) c FROM drafts")["c"]
    assert n_drafts == 7                        # adresi olmayan/hatalı ve tekrar incelemesi bekleyenler atlandı
    dp = pages["drafts"]
    assert win.stack.currentIndex() == 2 and dp.table.rowCount() == n_drafts
    # tek taslağı düzenle + onayla, sonra değiştir: onay düşmeli
    dp.table.selectRow(0)
    QApplication.processEvents()
    dp.approve_current()
    did = dp.current
    assert db.one("SELECT send_status FROM drafts WHERE id=?", (did,))["send_status"] == "approved"
    dp.e_body.setPlainText(dp.e_body.toPlainText() + "\nEk bir cümle.")
    dp.save()
    assert db.one("SELECT send_status FROM drafts WHERE id=?", (did,))["send_status"] == "needs_review"
    dp.diff()
    dp.table.selectAll()
    dp.approve_selected()                       # tek önizleme penceresi, tek onay
    assert db.one("SELECT COUNT(*) c FROM drafts WHERE send_status='approved'")["c"] == n_drafts
    dp.table.selectAll()
    dp.enqueue_selected()
    qp = pages["queue"]
    assert sq.queue_counts(db)["queued"] == n_drafts and win.stack.currentIndex() == 3
    qp.start()
    assert pump(lambda: not qp.running() and sq.queue_state(db)[0] == "idle")
    c = sq.queue_counts(db)
    assert (c["accepted"], c["perm_error"]) == (n_drafts - 1, 1)       # bounce@ adresi SMTP'de reddedildi
    assert len(list((win.ctx.paths.data / "demo_giden").glob("*.eml"))) == n_drafts - 1
    win.goto("replies")
    rp = pages["replies"]
    rp.load_demo()
    rp.load_demo()                              # ikinci kez: mükerrer yok
    assert pump(lambda: rp.table.rowCount() == 6)
    row = next(r for r in range(rp.table.rowCount()) if "gokay" in rp.table.item(r, 1).text())
    rp.table.selectRow(row)
    rp.classify()                               # model seçili değil -> kural tabanlı öneri
    assert pump(lambda: db.one("SELECT ai_json FROM messages WHERE id=?", (rp.current,))["ai_json"] is not None)
    pump(lambda: False, 0.4)
    assert rp.d_cat.currentData() == "docs_requested"
    rp.d_docs.setText("Proje dosyası, BOM, Tanıtım sunumu, Teknik rapor, Bütçe")
    rp.apply()
    u = db.one("SELECT * FROM institutions WHERE email_norm='sponsorluk@gokayhavacilik.example'")
    assert u["app_status"] == "docs_requested"
    assert db.one("SELECT COUNT(*) c FROM tasks WHERE institution_id=?", (u["id"],))["c"] == 5
    rp.reply_draft()
    assert db.one("SELECT COUNT(*) c FROM drafts WHERE kind='reply'")["c"] == 1
    win.goto("dashboard")
    pump(lambda: False, 0.3)
    d = pages["dashboard"]
    assert d.nums["docs"].text() == "1" and d.nums["awaiting"].text() == "2" and d.nums["support"].text() == "0"
    assert d.nums["errors"].text() == "2"       # 1 SMTP reddi + 1 DSN ile geri dönen
    win.goto("settings")
    pump(lambda: False, 0.2)
    pages["settings"].backup()
    assert pump(lambda: any(win.ctx.paths.backups.glob("yedek_*.zip")))
