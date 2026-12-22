"""Gönderim kuyruğu ekranı ve kuyruk iş parçacığı."""
from __future__ import annotations

import json
import logging
import time

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QTabWidget, QVBoxLayout, QWidget

from .. import imap, sendqueue as sq
from ..db import SEND_STATUS, get_limits
from ..timeutil import display
from .common import Ctx, FlowLayout, ask_password, confirm, fill_table, info, make_table, muted_css, selected_ids, warn

log = logging.getLogger("sponsormail.queue")


class QueueThread(QThread):
    """Kuyruğu arayüzü dondurmadan işler. Kendi DB bağlantısını kullanır."""
    tick = Signal(str, str, float)

    def __init__(self, ctx: Ctx):
        super().__init__()
        self.ctx, self._stop = ctx, False
        # arayüz iş parçacığında, arayüzün DB bağlantısıyla okunur; run() yalnız kendi bağlantısını kullanır
        self._factory = ctx.transport_factory()
        self._acc = dict(ctx.account())
        self._imap_ok = bool(ctx.db.get("imap_verified")) and self._acc.get("incoming") == "imap"
        self._pw = ctx.password

    def stop(self):
        self._stop = True

    def _sent_copy(self, db):
        acc = self._acc
        if self.ctx.demo or not acc.get("sent_copy") or not self._imap_ok or not self._pw:
            return None
        cfg, pw = imap.ImapConfig.from_account(acc), self._pw

        def after(ob, raw):
            conn = imap.connect(cfg, pw)
            try:
                folder = imap.find_sent_folder(conn)
                if not folder:
                    raise RuntimeError("Gönderilmiş klasörü bulunamadı")
                res = imap.append_sent(conn, folder, raw, ob["message_id"])
                db.x("UPDATE outbox SET sent_copy_status=? WHERE id=?", (res, ob["id"]))
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass
        return after

    def run(self):
        db = self.ctx.new_db()
        try:
            eng = sq.QueueEngine(db, self.ctx.paths, self._factory, after_accept=self._sent_copy(db))
            while not self._stop:
                try:
                    r = eng.step()
                except Exception as e:      # beklenmeyen hata: güvenli tarafta kal, kuyruğu durdur
                    log.exception("Kuyruk adımı beklenmeyen hata")
                    sq.recover(db)
                    sq.set_queue_state(db, "paused", f"Beklenmeyen hata: {type(e).__name__}: {e}")
                    self.tick.emit("paused", str(e), 0)
                    break
                self.tick.emit(r.status, r.detail, r.wait)
                if r.status in ("idle", "paused"):
                    break
                end = time.monotonic() + (min(r.wait, 5.0) if r.status == "waiting" else 0.2)
                while time.monotonic() < end and not self._stop:
                    time.sleep(0.1)
        finally:
            db.close()


class QueuePage(QWidget):
    def __init__(self, ctx: Ctx, main):
        super().__init__()
        self.ctx, self.main, self.thread = ctx, main, None
        self.last = ""
        lay = QVBoxLayout(self)
        self.state = QLabel()
        self.state.setWordWrap(True)
        self.state.setStyleSheet("font-size:14px;")
        lay.addWidget(self.state)
        self.bar = QProgressBar()
        lay.addWidget(self.bar)
        self.limits = QLabel()
        self.limits.setWordWrap(True)
        self.limits.setStyleSheet(muted_css())
        lay.addWidget(self.limits)
        h_w = QWidget()
        h = FlowLayout(h_w)
        self.b_start = QPushButton("▶ Başlat / Devam")
        self.b_pause = QPushButton("⏸ Duraklat")
        self.b_cancel = QPushButton("Bekleyenlerin hepsini iptal et")
        self.b_start.clicked.connect(self.start)
        self.b_pause.clicked.connect(self.pause)
        self.b_cancel.clicked.connect(self.cancel_all)
        for b in (self.b_start, self.b_pause, self.b_cancel):
            h.addWidget(b)
        lay.addWidget(h_w)
        self.tabs = QTabWidget()
        cols = ["Firma", "Alıcı", "Konu", "Durum", "Deneme", "Zaman", "Ayrıntı"]
        self.t_wait, self.t_ok, self.t_err = make_table(cols), make_table(cols), make_table(cols)
        for t, name, btns in (
                (self.t_wait, "Bekleyen / işlenen", [("Kuyruktan çıkar", lambda: self.remove(False)),
                                                    ("Çıkar ve bu adresi bir daha ekleme", lambda: self.remove(True))]),
                (self.t_ok, "Sunucunun kabul ettikleri", []),
                (self.t_err, "Hatalar ve belirsiz sonuçlar",
                 [("Yeniden kuyruğa al (hatalı)", self.retry), ("Belirsiz: Sent klasöründe ara", self.reconcile),
                  ("Belirsiz: gönderildi say", lambda: self.resolve(True)),
                  ("Belirsiz: gönderilmedi, yeniden kuyruğa al", lambda: self.resolve(False))])):
            w = QWidget()
            v = QVBoxLayout(w)
            v.addWidget(t)
            if btns:
                bh_w = QWidget()
                bh = FlowLayout(bh_w)
                for text, fn in btns:
                    b = QPushButton(text)
                    b.clicked.connect(fn)
                    bh.addWidget(b)
                v.addWidget(bh_w)
            self.tabs.addTab(w, name)
        lay.addWidget(self.tabs, 1)
        note = QLabel("“Sunucu kabul etti” yalnız posta sunucusunun iletiyi teslim aldığını gösterir; alıcıya ulaştığı, "
                      "okunduğu veya sponsorluğun kabul edildiği anlamına gelmez. Uygulama kapalıyken ya da bilgisayar uyurken gönderim yapılmaz.")
        note.setWordWrap(True)
        note.setStyleSheet(muted_css())
        lay.addWidget(note)

    def running(self) -> bool:
        return self.thread is not None and self.thread.isRunning()

    def refresh(self):
        db = self.ctx.db
        c = sq.queue_counts(db)
        state, reason = sq.queue_state(db)
        if state == "running" and not self.running():
            state = "paused"
        label = {"idle": "Boşta", "running": "ÇALIŞIYOR", "paused": "DURAKLATILDI"}[state]
        self.state.setText(f"<b>Kuyruk: {label}</b>" + (f" — {reason}" if reason and state == "paused" else "")
                           + (f"<br>{self.last}" if self.last and state == "running" else "")
                           + f"<br>Bekleyen: {c['queued'] + c['temp_error']} · Gönderiliyor: {c['sending']} · "
                             f"Kabul edilen: {c['accepted']} · Kalıcı hata: {c['perm_error']} · Belirsiz: {c['uncertain']}"
                           + (" · <b>DEMO: sahte SMTP, ağa gönderilmez</b>" if self.ctx.demo else ""))
        total = c["queued"] + c["temp_error"] + c["sending"] + c["accepted"] + c["perm_error"] + c["uncertain"]
        self.bar.setMaximum(max(1, total))
        self.bar.setValue(c["accepted"] + c["perm_error"] + c["uncertain"])
        lim = get_limits(db)
        self.limits.setText(f"Yerel tavanlar: iletiler arası {lim['interval_sec']} sn, saatte {lim['per_hour']}, günde {lim['per_day']}. "
                            "Bunlar ihtiyatlı YEREL ayarlardır; sağlayıcının resmî limiti değildir. Sunucunun kendi limitleri ve "
                            "ret yanıtları ayrıca geçerlidir (Ayarlar > Gönderim tavanları).")
        self.b_start.setEnabled(state != "running" and (c["queued"] + c["temp_error"]) > 0)
        self.b_pause.setEnabled(state == "running")
        rows = {"wait": [], "ok": [], "err": []}
        for o in db.q("SELECT o.*, i.name AS iname FROM outbox o JOIN institutions i ON i.id=o.institution_id ORDER BY o.id"):
            subj = json.loads(o["snapshot"]).get("subject", "")
            if o["state"] in ("queued", "sending", "temp_error"):
                key, detail = "wait", (o["last_error"] or "") + (f" · sonraki deneme: {display(o['next_attempt_at'])}" if o["next_attempt_at"] else "")
                when = o["updated_at"]
            elif o["state"] == "accepted":
                key, detail, when = "ok", (o["server_response"] or "") + (f" · {o['sent_copy_status']}" if o["sent_copy_status"] else ""), o["accepted_at"]
            elif o["state"] in ("perm_error", "uncertain"):
                key, detail, when = "err", f"{sq.ERROR_CLASS_TR.get(o['last_error_class'], '')}: {o['last_error']}", o["updated_at"]
            else:
                continue
            rows[key].append((o["id"], [o["iname"] or "(adı bilinmiyor)", o["to_email"], subj,
                                        SEND_STATUS.get(o["state"], o["state"]), (o["attempts"], o["attempts"]),
                                        (display(when), when or ""), detail]))
        for t, k in ((self.t_wait, "wait"), (self.t_ok, "ok"), (self.t_err, "err")):
            fill_table(t, rows[k], [170, 190, 220, 150, 55, 120])
        for i, (k, name) in enumerate((("wait", "Bekleyen / işlenen"), ("ok", "Sunucunun kabul ettikleri"),
                                       ("err", "Hatalar ve belirsiz sonuçlar"))):
            self.tabs.setTabText(i, f"{name} ({len(rows[k])})")

    # --- denetim ---
    def start(self):
        if self.running():
            return
        if not self.ctx.demo:
            acc = self.ctx.account()
            if not acc.get("email") or not acc.get("smtp_host"):
                warn(self, "Önce Ayarlar > Posta bağlantısı ekranında hesabı tanımlayıp SMTP testini yapın.")
                return self.main.goto("settings")
            if not self.ctx.password:
                pw = ask_password(self, acc["email"])
                if not pw:
                    return
                self.main.set_password(pw)
        sq.recover(self.ctx.db) if not self.running() else None
        sq.set_queue_state(self.ctx.db, "running")
        self.thread = QueueThread(self.ctx)
        self.thread.tick.connect(self.on_tick, Qt.QueuedConnection)
        self.thread.finished.connect(self.on_finished, Qt.QueuedConnection)
        self.thread.start()
        self.refresh()

    def on_tick(self, status, detail, wait):
        if status == "waiting":
            self.last = f"{detail} — yaklaşık {int(wait)} sn sonra devam"
        else:
            self.last = detail
        self.ctx.data_changed.emit()

    def on_finished(self):
        self.ctx.data_changed.emit()

    def pause(self):
        sq.set_queue_state(self.ctx.db, "paused", "Kullanıcı duraklattı")
        self.refresh()

    def shutdown(self):
        if self.running():
            sq.set_queue_state(self.ctx.db, "paused", "Uygulama kapatıldı")
            self.thread.stop()
            self.thread.wait(40000)

    def cancel_all(self):
        if confirm(self, "Bekleyen bütün iletiler kuyruktan çıkarılsın mı? (Gönderilmiş olanlar etkilenmez.)"):
            n = sq.cancel_all_pending(self.ctx.db)
            info(self, f"{n} ileti kuyruktan çıkarıldı.")
            self.ctx.data_changed.emit()

    def remove(self, never: bool):
        errs = [e for e in (sq.remove_from_queue(self.ctx.db, i, never) for i in selected_ids(self.t_wait)) if e]
        if errs:
            warn(self, "\n".join(sorted(set(errs))))
        self.ctx.data_changed.emit()

    def retry(self):
        errs = [e for e in (sq.requeue_failed(self.ctx.db, i) for i in selected_ids(self.t_err)) if e]
        if errs:
            warn(self, "\n".join(sorted(set(errs))))
        self.ctx.data_changed.emit()

    def resolve(self, sent: bool):
        ids = [i for i in selected_ids(self.t_err)
               if self.ctx.db.one("SELECT state FROM outbox WHERE id=?", (i,))["state"] == "uncertain"]
        if not ids:
            return warn(self, "Önce 'sonuç belirsiz' durumundaki iletileri seçin.")
        q = ("Seçili iletiler GÖNDERİLDİ sayılacak ve yeniden gönderilmeyecek." if sent else
             "Seçili iletiler yeniden kuyruğa alınacak. İleti aslında ulaştıysa alıcı İKİNCİ KEZ alabilir. "
             "Önce webmail'deki Gönderilmiş klasörünü kontrol etmeniz önerilir.")
        if confirm(self, q + "\n\nDevam edilsin mi?"):
            for i in ids:
                sq.resolve_uncertain(self.ctx.db, i, sent, "kullanıcı kararı")
            self.ctx.data_changed.emit()

    def reconcile(self):
        if self.ctx.demo or not self.ctx.db.get("imap_verified") or not self.ctx.password \
                or self.ctx.account().get("incoming") != "imap":
            return warn(self, "Bu işlem doğrulanmış bir IMAP bağlantısı ve oturum şifresi gerektirir (POP3 'Gönderilmiş' "
                              "klasörünü göremez). Webmail'deki (webmail.etu.edu.tr) Gönderilmiş klasörüne bakıp sonucu elle işaretleyin.")
        ids = selected_ids(self.t_err)
        cfg, pw = imap.ImapConfig.from_account(self.ctx.account()), self.ctx.password

        def job(db):
            conn = imap.connect(cfg, pw)
            try:
                folder = imap.find_sent_folder(conn)
                if not folder:
                    raise RuntimeError("Gönderilmiş klasörü bulunamadı")
                found = 0
                for i in ids:
                    ob = db.one("SELECT * FROM outbox WHERE id=? AND state='uncertain'", (i,))
                    if ob and imap.sent_contains(conn, folder, ob["message_id"]):
                        sq.resolve_uncertain(db, i, True, f"{folder} klasöründe bulundu")
                        found += 1
                return found, len(ids)
            finally:
                conn.logout()
        self.ctx.run(job, lambda r: info(self, f"{r[1]} iletiden {r[0]} tanesi Gönderilmiş klasöründe bulundu ve "
                                               "'kabul edildi' yapıldı. Bulunamayanlar belirsiz kalır (sunucu kopyayı "
                                               "kaydetmiyor olabilir); bunları elle değerlendirin."),
                     busy="Gönderilmiş klasörü aranıyor…")
