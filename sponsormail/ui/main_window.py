"""Ana pencere, Özet ekranı, eşitleme zamanlayıcısı."""
from __future__ import annotations

import logging
from datetime import timedelta

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QMainWindow, QMessageBox, QPlainTextEdit, QStackedWidget, QVBoxLayout, QWidget)

from .. import imap, pop3, sendqueue as sq, service, tracking
from ..db import get_limits
from ..team import APP_NAME, get_team
from ..timeutil import display, now_utc, to_iso
from .common import Ctx, PageContainer, ask_password, muted, scroll_wrap, warn
from .drafts_page import DraftsPage
from .institutions_page import InstitutionsPage
from .queue_page import QueuePage
from .replies_page import RepliesPage
from .settings_page import SettingsPage
from .setup_wizard import SetupWizard, needs_setup

log = logging.getLogger("sponsormail.ui")

STYLE = """
QWidget { font-size: 13px; }
QListWidget#nav { background: #1f2a37; color: #e5e9ef; border: none; font-size: 14px; outline: 0; }
QListWidget#nav::item { padding: 11px 14px; }
QListWidget#nav::item:selected { background: #2f6fde; color: white; }
QPushButton { padding: 5px 10px; }
QGroupBox { font-weight: bold; margin-top: 10px; }
QGroupBox::title { subcontrol-origin: margin; left: 8px; }
QFrame#card { background: palette(base); border: 1px solid palette(mid); border-radius: 6px; }
QLabel#cardnum { font-size: 26px; font-weight: bold; }
QLabel#banner { background: #fff3cd; color: #664d03; padding: 6px 10px; }
"""


class Dashboard(QWidget):
    CARDS = [("new", "Yeni yanıtlar", "replies"), ("awaiting", "Yanıt bekleyen firmalar", "institutions"),
             ("docs", "Bilgi/belge isteyenler", "institutions"), ("support", "Sponsor olanlar", "institutions"),
             ("queue", "Kuyrukta bekleyen", "queue"), ("errors", "Gönderim hatası / belirsiz", "queue"),
             ("review", "Eşleşmesi incelenecek yanıt", "replies"), ("drafts", "Onay bekleyen taslak", "drafts")]

    def __init__(self, ctx: Ctx, main):
        super().__init__()
        self.ctx, self.main = ctx, main
        v = QVBoxLayout(self)
        guide = QLabel("<b>Nasıl kullanılır?</b> &nbsp;1) <b>Firmalar</b> → <i>Listeyi yükle</i> ile ortak sponsor "
                       "listesini aç; sana atanan firmalar gelir. &nbsp;2) Firmaları seç → <i>İlk mail taslağı hazırla</i>. "
                       "&nbsp;3) <b>Taslaklar</b> → oku, gerekirse düzelt → <i>Önizle ve onayla</i> → <i>Kuyruğa ekle</i>. "
                       "&nbsp;4) <b>Gönderim kuyruğu</b> → <i>Başlat</i>. Yanıtlar <b>Gelen yanıtlar</b>'a düşer.")
        guide.setWordWrap(True)
        guide.setStyleSheet("background:#eef4ff;color:#1b2b45;padding:8px;border-radius:4px;")
        v.addWidget(guide)
        grid = QGridLayout()
        self.nums = {}
        for i, (key, title, _page) in enumerate(self.CARDS):
            card = QFrame()
            card.setObjectName("card")
            cv = QVBoxLayout(card)
            n = QLabel("0")
            n.setObjectName("cardnum")
            cv.addWidget(n)
            cv.addWidget(QLabel(title))
            self.nums[key] = n
            grid.addWidget(card, i // 4, i % 4)
        v.addLayout(grid)
        self.money = QLabel()
        self.money.setWordWrap(True)
        v.addWidget(self.money)
        h = QHBoxLayout()
        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(QLabel("<b>Yaklaşan tarihler ve açık görevler</b>"))
        self.dates = QPlainTextEdit()
        self.dates.setReadOnly(True)
        left.addWidget(self.dates)
        right.addWidget(QLabel("<b>Kuyruk ve bağlantı sağlığı</b>"))
        self.health = QLabel()
        self.health.setWordWrap(True)
        self.health.setAlignment(Qt.AlignTop)
        self.health.setTextInteractionFlags(Qt.TextSelectableByMouse)
        right.addWidget(self.health, 1)
        h.addLayout(left, 1)
        h.addLayout(right, 1)
        v.addLayout(h, 1)

    def refresh(self):
        db = self.ctx.db
        one = lambda sql: db.one(sql)["c"]
        c = sq.queue_counts(db)
        vals = {
            "new": one("SELECT COUNT(*) c FROM messages WHERE direction='in' AND is_new=1 AND kind='human'"),
            "awaiting": one("SELECT COUNT(*) c FROM institutions WHERE app_status='awaiting' AND has_new_reply=0"),
            "docs": one("SELECT COUNT(*) c FROM institutions WHERE app_status='docs_requested'"),
            "support": one("SELECT COUNT(*) c FROM institutions WHERE app_status='support_confirmed'"),
            "queue": c["queued"] + c["temp_error"], "errors": c["perm_error"] + c["uncertain"],
            "review": one("SELECT COUNT(*) c FROM messages WHERE direction='in' AND needs_review=1"),
            "drafts": one("SELECT COUNT(*) c FROM drafts WHERE send_status IN ('draft','needs_review')"),
        }
        for k, n in vals.items():
            self.nums[k].setText(str(n))
        # para birimleri ASLA birbirine eklenmez; söz ile alınan ödeme ayrı gösterilir
        pl = db.q("SELECT pledge_currency cur, SUM(pledge_amount) s, COUNT(*) n FROM institutions "
                  "WHERE app_status='support_confirmed' AND pledge_amount IS NOT NULL GROUP BY pledge_currency")
        unspecified = one("SELECT COUNT(*) c FROM institutions WHERE app_status='support_confirmed' AND pledge_amount IS NULL")
        rc = db.q("SELECT received_currency cur, SUM(received_amount) s FROM institutions WHERE received_amount IS NOT NULL "
                  "GROUP BY received_currency")
        self.money.setText(
            "<b>Sponsorluk sözü:</b> " + (" · ".join(f"{r['s']:,.0f} {r['cur']} ({r['n']} firma)" for r in pl) or "—")
            + (f" · tutarı belirtilmeyen: {unspecified} firma" if unspecified else "")
            + " &nbsp;|&nbsp; <b>Fiilen alınan:</b> " + (" · ".join(f"{r['s']:,.0f} {r['cur']}" for r in rc) or "—")
            + f" <span style='color:{muted()}'>(farklı para birimleri toplanmaz)</span>")
        horizon = to_iso(now_utc() + timedelta(days=21))
        lines = []
        for t in db.q("SELECT t.*, i.name FROM tasks t LEFT JOIN institutions i ON i.id=t.institution_id WHERE t.done=0 "
                      "ORDER BY t.due_at IS NULL, t.due_at LIMIT 40"):
            lines.append(f"{display(t['due_at'], False) or '  tarihsiz '}  {t['name'] or ''}: {t['title']}")
        for r in db.q("SELECT name, followup_at FROM institutions WHERE followup_at IS NOT NULL AND followup_at<=? "
                      "AND app_status NOT IN ('negative','withdrawn') ORDER BY followup_at", (horizon,)):
            lines.append(f"{display(r['followup_at'], False)}  {r['name']}: takip tarihi")
        self.dates.setPlainText("\n".join(lines) or "Yaklaşan tarih veya açık görev yok.")
        state, reason = sq.queue_state(db)
        lim = get_limits(db)
        st = db.one("SELECT * FROM imap_state ORDER BY synced_at DESC LIMIT 1")
        hs = tracking.history_stats(db)
        a = db.get("ai", {}) or {}
        acc = self.ctx.account()
        t = get_team(db)
        rows = [
            f"<b>Kuyruk:</b> {'çalışıyor' if state == 'running' and self.main.pages['queue'].running() else 'duraklatıldı' if state != 'idle' else 'boşta'}"
            + (f" — {reason}" if reason and state != "idle" else ""),
            f"<b>Gönderim hızı:</b> {lim['interval_sec']} sn aralık, en çok {lim['per_hour']}/saat, {lim['per_day']}/gün",
            f"<b>Her mailde CC:</b> {t.get('team_email') or '— (Ayarlar > Takım)'}",
            "<b>Mod:</b> DEMO — sahte SMTP, gerçek posta gönderilmez" if self.ctx.demo else
            f"<b>Hesap:</b> {acc.get('email') or 'tanımlı değil (Ayarlar > Posta hesabı)'}",
            f"<b>SMTP:</b> {'tam doğrulandı ' + display(db.get('smtp_verified')) if db.get('smtp_verified') else 'kimlik doğrulamasıyla sınanmadı'}",
            f"<b>Gelen posta ({(acc.get('incoming') or 'pop3').upper()}):</b> {('doğrulandı; son eşitleme ' + (display(st['synced_at']) if st else 'henüz yok')) if db.get('imap_verified') else 'doğrulanmadı — yanıtlar elle (.eml/.mbox) içe aktarılmalı'}",
            f"<b>Oturum şifresi:</b> {'bellekte (kapatınca silinir)' if self.ctx.password else 'girilmedi'}",
            *([f"<b>Yerel AI:</b> {a.get('model')}"] if a.get("model") else []),
            *(["<b>İçe aktarılan eski yazışmalar:</b> " + "; ".join(f"{x}: {n} ileti, {k} adres"
                                                               for x, n, k in hs["by_account"])] if hs["by_account"] else []),
            f"<span style='color:{muted()}'>Uygulama kapalıyken veya bilgisayar uyurken gönderim ve eşitleme yapılmaz.</span>",
        ]
        self.health.setText("<br><br>".join(rows))


class MainWindow(QMainWindow):
    NAV = [("dashboard", "Özet"), ("institutions", "Firmalar"), ("drafts", "Taslaklar"), ("queue", "Gönderim kuyruğu"),
           ("replies", "Gelen yanıtlar"), ("settings", "Ayarlar")]

    def __init__(self, ctx: Ctx, lock: service.AppLock):
        super().__init__()
        self.ctx, self.lock, self._syncing = ctx, lock, False
        from .. import __version__
        self.setWindowTitle(f"{APP_NAME} {__version__}" + (" — DEMO" if ctx.demo else ""))
        self._fit_to_screen()
        self.setStyleSheet(STYLE)
        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        if ctx.demo:
            b = QLabel("DEMO MODU — ayrı veritabanı, sahte gönderim. Hiçbir gerçek mail gitmez. Örnek liste: "
                       + str(ctx.paths.data / "demo_ornekler" / "demo_firmalar.csv"))
            b.setObjectName("banner")
            outer.addWidget(b)
        h = QHBoxLayout()
        h.setSpacing(0)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(180)
        self.stack = QStackedWidget()
        self.pages = {}
        builders = {"dashboard": Dashboard, "institutions": InstitutionsPage, "drafts": DraftsPage, "queue": QueuePage,
                    "replies": RepliesPage, "settings": SettingsPage}
        for key, title in self.NAV:
            it = QListWidgetItem(title)
            it.setData(Qt.UserRole, key)
            self.nav.addItem(it)
        for key, _ in self.NAV:
            self.pages[key] = builders[key](ctx, self)
            holder = PageContainer()
            hl = QVBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.addWidget(self.pages[key])
            wrap = QWidget()
            wl = QVBoxLayout(wrap)
            wl.addWidget(holder)
            # sayfa pencereye sığmıyorsa (küçük dizüstü ekranı, yüksek DPI) alanları ezmek yerine kaydırılır
            sc = scroll_wrap(wrap, horizontal=True)
            self.stack.addWidget(sc)
        h.addWidget(self.nav)
        h.addWidget(self.stack, 1)
        outer.addLayout(h, 1)
        self.setCentralWidget(central)
        self.nav.currentRowChanged.connect(self._page_changed)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(150)
        self._refresh_timer.timeout.connect(self.refresh)
        ctx.data_changed.connect(self._refresh_timer.start)
        ctx.status.connect(lambda s: self.statusBar().showMessage(s, 0 if s.endswith("…") else 6000))
        self.sync_timer = QTimer(self)
        self.sync_timer.timeout.connect(self.sync_now)
        self.apply_sync_interval()
        rec = sq.recover(ctx.db)
        if rec["uncertain"]:
            QTimer.singleShot(400, lambda: QMessageBox.warning(
                self, "Belirsiz gönderim",
                f"Önceki oturum {rec['uncertain']} iletiyi gönderirken yarıda kesilmiş. Bu iletilerin sunucuya ulaşıp "
                "ulaşmadığı bilinmiyor; otomatik olarak yeniden GÖNDERİLMEYECEK.\nGönderim kuyruğu > Hatalar sekmesinden inceleyin."))
        self.nav.setCurrentRow(0)
        QTimer.singleShot(600, self._startup_password)

    def _fit_to_screen(self):
        """Pencereyi ekranın kullanılabilir alanına sığdırır (1366×768 ve %125-%200 ölçekte de taşmaz)."""
        self.setMinimumSize(600, 300)
        scr = self.screen() or QApplication.primaryScreen()
        if scr is None:
            self.resize(1280, 800)
            return
        av = scr.availableGeometry()
        w, h = min(1400, int(av.width() * 0.94)), min(880, int(av.height() * 0.92))
        self.resize(max(600, w), max(300, h))
        self.move(av.x() + (av.width() - self.width()) // 2, av.y() + max(0, (av.height() - self.height()) // 3))

    def unsaved_pages(self):
        return [k for k in ("institutions", "drafts") if hasattr(self.pages.get(k), "is_dirty") and self.pages[k].is_dirty()]

    def goto(self, key: str):
        self.nav.setCurrentRow([k for k, _ in self.NAV].index(key))

    def _page_changed(self, row: int):
        self.stack.setCurrentIndex(row)
        self.refresh()

    def refresh(self):
        key = self.NAV[self.stack.currentIndex()][0]
        try:
            self.pages[key].refresh()
        except Exception:
            log.exception("Ekran yenilenemedi: %s", key)
            raise
        db = self.ctx.db
        badges = {
            "replies": db.one("SELECT COUNT(*) c FROM messages WHERE direction='in' AND (is_new=1 OR needs_review=1)")["c"],
            "drafts": db.one("SELECT COUNT(*) c FROM drafts WHERE send_status IN ('draft','needs_review','approved')")["c"],
            "queue": db.one("SELECT COUNT(*) c FROM outbox WHERE state IN ('queued','temp_error','sending','uncertain')")["c"],
        }
        for i, (k, title) in enumerate(self.NAV):
            self.nav.item(i).setText(f"{title}  ({badges[k]})" if badges.get(k) else title)

    # --- oturum şifresi ve eşitleme ---
    def set_password(self, pw: str):
        self.ctx.password = pw
        service.register_secret(pw)

    def _startup_password(self):
        if needs_setup(self.ctx):
            if SetupWizard(self.ctx, self).exec():
                self.pages["settings"]._loaded = False
                self.refresh()
        acc = self.ctx.account()
        if self.ctx.demo or not acc.get("email") or self.ctx.password:
            return
        pw = ask_password(self, acc["email"])
        if pw:
            self.set_password(pw)
            self.sync_now()             # kapalıyken kaçırılan dönem UID ile tamamlanır
            self.refresh()

    def apply_sync_interval(self):
        minutes = int((self.ctx.db.get("sync", {}) or {}).get("minutes", 10))
        self.sync_timer.start(max(2, minutes) * 60 * 1000)

    def sync_now(self, manual: bool = False, full: bool = False):
        ctx = self.ctx
        if ctx.demo or not ctx.db.get("imap_verified") or not ctx.password:
            if manual:
                warn(self, "Eşitleme için doğrulanmış gelen posta bağlantısı (POP3/IMAP) ve oturum şifresi gerekir "
                           "(Ayarlar > Posta bağlantısı). O zamana kadar yanıtları .eml/.mbox olarak içe aktarabilirsiniz.")
            return
        if self._syncing:
            return
        self._syncing = True
        acc, pw, paths = ctx.account(), ctx.password, ctx.paths
        is_pop = acc.get("incoming", "pop3") == "pop3"
        cfg = (pop3.Pop3Config if is_pop else imap.ImapConfig).from_account(acc)
        days = int((ctx.db.get("sync", {}) or {}).get("first_days", 120))

        def job(db):
            if is_pop:
                conn = pop3.connect(cfg, pw)
                try:
                    return pop3.sync_pop3(db, paths, conn, cfg.email, first_days=days, full_rescan=full)
                finally:
                    pop3.close(conn)
            conn = imap.connect(cfg, pw)
            try:
                return imap.sync_folder(db, paths, conn, cfg.email, "INBOX", first_days=days, full_rescan=full)
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass

        def done(rep):
            self._syncing = False
            ctx.status.emit("Eşitleme: " + rep.summary())

        def err(msg):
            self._syncing = False
            ctx.status.emit("Eşitleme başarısız: " + msg)
            if manual:
                warn(self, "Eşitleme başarısız: " + msg)
        ctx.run(job, done, err, busy="Gelen kutusu eşitleniyor…")

    def restore_and_quit(self, zip_path) -> bool:
        """Tüm bağlantıları kapatıp güvenli geri yüklemeyi çalıştırır. Başarılıysa uygulama kapanır; başarısızsa
        mevcut veriler korunmuştur, veritabanı yeniden açılır ve uygulama çalışmaya devam eder."""
        from ..db import Database
        self.sync_timer.stop()
        self.pages["queue"].shutdown()
        self.ctx.pool.waitForDone(30000)
        self.ctx.db.close()
        mode = "demo" if self.ctx.demo else "real"
        try:
            res = service.restore_backup(self.ctx.paths, zip_path, expect_mode=mode)
        except (service.BackupError, service.RestoreError) as e:
            self.ctx.db = Database(self.ctx.paths.db, backup_dir=self.ctx.paths.backups)
            self.apply_sync_interval()
            QMessageBox.critical(self, "Geri yükleme yapılmadı", f"{e}\n\nMevcut verilerin değişmedi.")
            self.ctx.data_changed.emit()
            return False
        self._restored = True
        self._refresh_timer.stop()
        self.ctx.blockSignals(True)            # kapalı veritabanına erişen yenileme olmasın
        QMessageBox.information(self, "Geri yükleme tamamlandı",
                                f"Yedek geri yüklendi.\nÖnceki durumun güvenlik yedeği: {res.safety_backup}\n\n"
                                "Uygulama şimdi kapanacak; yeniden açın.")
        self.lock.release()
        QApplication.instance().exit(0)
        return True

    def closeEvent(self, ev):
        if getattr(self, "_restored", False):
            return ev.accept()
        for key in self.unsaved_pages():
            self.goto(key)
            if not self.pages[key].confirm_leave():
                return ev.ignore()
        q = self.pages["queue"]
        if q.running():
            if QMessageBox.question(self, "Kuyruk çalışıyor",
                                    "Gönderim kuyruğu çalışıyor. Kapatırsanız kuyruk duraklar (şu anki ileti tamamlanır) ve "
                                    "uygulama kapalıyken gönderim yapılmaz. Kapatılsın mı?") != QMessageBox.Yes:
                return ev.ignore()
            q.shutdown()
        self.ctx.pool.waitForDone(5000)
        self.ctx.password = None
        try:
            self.ctx.db.close()
        except Exception:
            pass
        self.lock.release()
        ev.accept()
