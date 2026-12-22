"""Gelen yanıtlar: konuşma görünümü, AI önerisi ve kanıt, kullanıcı kararı, elle ilişkilendirme, yanıt taslağı."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget)

from .. import ai, compose, demo, tracking
from ..db import APP_STATUS
from ..institutions import normalize_email
from ..mailparse import strip_quoted
from ..timeutil import display
from .common import (Ctx, FlowLayout, apply_filter, confirm, danger, fill_table, info, make_table, muted_css,
                     scroll_wrap, selected_ids, show_text, warn)

KIND_TR = {"human": "Yanıt", "auto_reply": "Otomatik yanıt", "dsn": "Teslim hatası (DSN)"}
STRENGTH_TR = {"strong": "Kesin", "weak": "ZAYIF — inceleyin", "manual": "Elle", "none": "Eşleşmedi"}


class PickInstitution(QDialog):
    def __init__(self, ctx: Ctx, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Yanıtı bir firmaya ilişkilendir")
        self.resize(640, 480)
        v = QVBoxLayout(self)
        s = QLineEdit()
        s.setPlaceholderText("Ara…")
        v.addWidget(s)
        self.t = make_table(["Firma", "E-posta", "Durum"], multi=False)
        fill_table(self.t, [(r["id"], [r["name"] or "(adı bilinmiyor)", r["email"], APP_STATUS[r["app_status"]]])
                            for r in ctx.db.q("SELECT * FROM institutions ORDER BY name")], [260, 220])
        s.textChanged.connect(lambda x: apply_filter(self.t, x))
        v.addWidget(self.t)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def chosen(self):
        ids = selected_ids(self.t)
        return ids[0] if ids else None


class RepliesPage(QWidget):
    def __init__(self, ctx: Ctx, main):
        super().__init__()
        self.ctx, self.main, self.current, self._sig = ctx, main, None, "x"
        lay = QVBoxLayout(self)
        bar_w = QWidget()
        bar = FlowLayout(bar_w)
        self.filter = QComboBox()
        for k, s in (("todo", "Yeni / karar bekleyenler"), ("review", "Eşleşmesi incelenecekler"), ("all", "Tüm gelenler"),
                     ("dsn", "Teslim hataları"), ("auto", "Otomatik yanıtlar")):
            self.filter.addItem(s, k)
        self.filter.currentIndexChanged.connect(self.refresh)
        bar.addWidget(QLabel("Göster:"))
        bar.addWidget(self.filter)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Ara…")
        self.search.textChanged.connect(lambda t: apply_filter(self.table, t))
        self.search.setMinimumWidth(220)
        bar.addWidget(self.search)
        for text, fn in (("Şimdi eşitle", lambda: self.main.sync_now(manual=True)),
                         ("Yanıt içe aktar (.eml/.mbox)…", self.import_files)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            bar.addWidget(b)
        if ctx.demo:
            b = QPushButton("DEMO: sahte yanıtları yükle")
            b.clicked.connect(self.load_demo)
            bar.addWidget(b)
        lay.addWidget(bar_w)
        self.sync_info = QLabel()
        self.sync_info.setWordWrap(True)
        self.sync_info.setStyleSheet(muted_css())
        lay.addWidget(self.sync_info)
        split = QSplitter(Qt.Horizontal)
        self.table = make_table(["Tarih", "Kimden", "Konu", "Tür", "Firma", "Eşleşme", "Karar / öneri"])
        self.table.itemSelectionChanged.connect(self.on_select)
        split.addWidget(self.table)
        split.setChildrenCollapsible(False)
        self.table.setMinimumWidth(260)
        pn = scroll_wrap(self._panel())
        split.addWidget(pn)
        split.setSizes([640, 640])
        lay.addWidget(split, 1)

    def _panel(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.head = QLabel("Bir ileti seçin")
        self.head.setWordWrap(True)
        self.head.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.head)
        self.conv = QPlainTextEdit()        # düz metin: HTML/script/uzak resim hiç çalıştırılmaz
        self.conv.setReadOnly(True)
        v.addWidget(self.conv, 3)
        h = QHBoxLayout()
        for text, fn in (("Seçilenler için öneri üret", self.classify), ("Firmaya ilişkilendir…", self.link),
                         ("Yanıt taslağı oluştur", self.reply_draft)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            h.addWidget(b)
        v.addLayout(h)
        self.sugg = QLabel()
        self.sugg.setWordWrap(True)
        self.sugg.setTextFormat(Qt.RichText)
        self.sugg.setStyleSheet("background:#eef3f8;color:#1c2b3a;padding:8px;border-radius:4px;")
        v.addWidget(self.sugg)
        form = QFormLayout()
        self.d_cat = QComboBox()
        for k, s in ai.CATEGORIES.items():
            self.d_cat.addItem(s, k)
        self.d_docs = QLineEdit()
        self.d_docs.setPlaceholderText("virgülle ayırın: Transkript, CV, …")
        self.d_deadline = QLineEdit()
        self.d_deadline.setPlaceholderText("GG.AA.YYYY")
        self.d_amount = QLineEdit()
        self.d_amount.setPlaceholderText("belirtilmedi")
        self.d_cur = QComboBox()
        self.d_cur.addItem("—", None)
        for c in ai.CURRENCIES:
            self.d_cur.addItem(c, c)
        self.d_freq = QComboBox()
        self.d_freq.addItem("—", None)
        for k, s in ai.FREQUENCIES.items():
            self.d_freq.addItem(s, k)
        form.addRow("Kategori (sizin kararınız):", self.d_cat)
        form.addRow("İstenen belgeler:", self.d_docs)
        form.addRow("Son tarih:", self.d_deadline)
        ah = QHBoxLayout()
        ah.addWidget(self.d_amount)
        ah.addWidget(self.d_cur)
        ah.addWidget(self.d_freq)
        form.addRow("Destek tutarı:", ah)
        v.addLayout(form)
        self.apply_btn = QPushButton("Kararı uygula (firmanın durumunu günceller, görevleri oluşturur)")
        self.apply_btn.clicked.connect(self.apply)
        v.addWidget(self.apply_btn)
        return w

    def refresh(self):
        db = self.ctx.db
        acc = self.ctx.account()
        st = db.one("SELECT * FROM imap_state ORDER BY synced_at DESC LIMIT 1")
        if self.ctx.demo:
            self.sync_info.setText("DEMO modu: gerçek posta kutusuna bağlanılmaz. Sahte yanıtları düğmeyle yükleyin.")
        elif db.get("imap_verified"):
            self.sync_info.setText(f"Gelen posta doğrulandı ({(acc.get('incoming') or 'pop3').upper()}, {acc.get('imap_host')}). Son eşitleme: {display(st['synced_at']) if st else 'henüz yok'}. "
                                   "Eşitleme yalnız uygulama açıkken ve oturum şifresi girilmişken çalışır; açılışta kaçırılan dönem UID/UIDL ile tamamlanır.")
        else:
            self.sync_info.setText("Gelen posta bağlantısı doğrulanmadı: yanıtlar otomatik alınamaz. Ayarlar'dan POP3/IMAP'i sınayın veya yanıtları "
                                   ".eml/.mbox olarak içe aktarın. Gmail'e gelen eski yanıtlar yalnız içe aktarımla görünür.")
        mode = self.filter.currentData()
        rows = []
        for m in db.q("SELECT m.*, i.name AS iname FROM messages m LEFT JOIN institutions i ON i.id=m.institution_id "
                      "WHERE m.direction='in' ORDER BY COALESCE(m.date_utc, m.created_at) DESC"):
            if mode == "todo" and not (m["is_new"] or m["needs_review"]):
                continue
            if mode == "review" and not m["needs_review"]:
                continue
            if mode == "dsn" and m["kind"] != "dsn":
                continue
            if mode == "auto" and m["kind"] != "auto_reply":
                continue
            dec = ""
            if m["user_category"]:
                dec = "✔ " + ai.CATEGORIES.get(m["user_category"], m["user_category"])
            elif m["ai_json"]:
                a = json.loads(m["ai_json"])
                dec = ("AI: " if a.get("source") == "ai" else "Kural: ") + ai.CATEGORIES.get(a["category"], "") + \
                      (" (ELLE İNCELEYİN)" if a.get("needs_manual") else "")
            when = m["date_utc"] or m["created_at"]
            rows.append((m["id"], [(display(when), when), m["from_addr"], m["subject"], KIND_TR.get(m["kind"], m["kind"]),
                                   m["iname"] or ("—" if not m["institution_id"] else "(adı bilinmiyor)"),
                                   f"{STRENGTH_TR.get(m['match_strength'], '')} · {m['match_method']}", dec]))
        fill_table(self.table, rows, [115, 190, 220, 110, 160, 190])
        apply_filter(self.table, self.search.text())
        self.load_panel()

    def on_select(self):
        ids = selected_ids(self.table)
        self.current = ids[0] if len(ids) == 1 else None
        self.load_panel()

    def load_panel(self):
        db = self.ctx.db
        m = db.one("SELECT * FROM messages WHERE id=?", (self.current,)) if self.current else None
        sig = (m["id"], m["ai_json"], m["institution_id"], m["user_category"]) if m else None
        if sig == self._sig:
            return
        self._sig = sig
        self.apply_btn.setEnabled(bool(m) and m["kind"] != "dsn")
        if not m:
            self.head.setText("Bir ileti seçin")
            self.conv.setPlainText("")
            self.sugg.setText("")
            return
        inst = db.one("SELECT * FROM institutions WHERE id=?", (m["institution_id"],)) if m["institution_id"] else None
        self.head.setText(f"<b>{m['subject']}</b><br>{m['from_name']} &lt;{m['from_addr']}&gt; — {display(m['date_utc'] or m['created_at'])}"
                          f"<br>Firma: {(inst['name'] or inst['email']) if inst else '<b>ilişkilendirilmedi</b>'} · "
                          f"Eşleşme: {STRENGTH_TR.get(m['match_strength'])} ({m['match_method'] or '-'})"
                          + (f" · Durum: {APP_STATUS[inst['app_status']]}" if inst else ""))
        parts = []
        if m["kind"] == "dsn":
            parts.append(f"TESLİM HATASI BİLDİRİMİ\nBaşarısız alıcı: {m['dsn_recipient'] or '?'}\nEylem: {m['dsn_action'] or '?'}  "
                         f"Durum kodu: {m['dsn_status'] or '?'}\nYalnız bu alıcıya giden ileti etkilenir.\n")
        thread = db.q("SELECT * FROM messages WHERE institution_id=? ORDER BY COALESCE(date_utc, created_at)",
                      (m["institution_id"],)) if m["institution_id"] else [m]
        for x in thread:
            who = "SİZ →" if x["direction"] == "out" else f"← {x['from_addr']}"
            mark = "  ◀ SEÇİLİ İLETİ" if x["id"] == m["id"] else ""
            parts.append(f"{'━' * 60}\n{display(x['date_utc'] or x['created_at'])}  {who}  [{KIND_TR.get(x['kind'], 'Giden')}]{mark}\n"
                         f"Konu: {x['subject']}\n\n{(x['body_text'] or '').strip()[:6000]}\n")
        self.conv.setPlainText("\n".join(parts))
        a = json.loads(m["ai_json"]) if m["ai_json"] else None
        if a:
            amount = (f"{a['support_amount']:g} {a['support_currency'] or '(para birimi belirtilmedi)'}"
                      if a.get("support_amount") else "belirtilmedi")
            txt = (f"<b>{'AI önerisi' if a.get('source') == 'ai' else 'Kural tabanlı öneri (AI yok)'}:</b> "
                   f"{ai.CATEGORIES.get(a['category'])} — güven %{int(a['confidence'] * 100)}"
                   f"{' — <b>ELLE İNCELEME GEREKLİ</b>' if a.get('needs_manual') else ''}<br>"
                   f"<b>Kanıt:</b> {('“' + a['evidence'] + '”') if a.get('evidence') else '<i>doğrulanmış kanıt yok</i>'}<br>"
                   f"<b>İstenen belgeler:</b> {', '.join(a['requested_documents']) or '—'} · <b>Son tarih:</b> {a.get('deadline') or '—'} · "
                   f"<b>Tutar:</b> {amount}<br><b>Sonraki adım:</b> {a.get('next_step') or '—'}")
            if a.get("problems"):
                txt += f"<br><span style='color:{danger()}'>⚠ " + "<br>⚠ ".join(a["problems"]) + "</span>"
            self.sugg.setText(txt)
            if not m["user_category"]:
                self.d_cat.setCurrentIndex(self.d_cat.findData(a["category"] if not (a.get("needs_manual") and a["category"] == "support_confirmed") else "other"))
                self.d_docs.setText(", ".join(a["requested_documents"]))
                self.d_deadline.setText(display(a["deadline"] + "T09:00:00Z", False) if a.get("deadline") else "")
                self.d_amount.setText(f"{a['support_amount']:g}" if a.get("support_amount") else "")
                self.d_cur.setCurrentIndex(max(0, self.d_cur.findData(a.get("support_currency"))))
                self.d_freq.setCurrentIndex(max(0, self.d_freq.findData(a.get("support_frequency"))))
        else:
            self.sugg.setText("Henüz öneri yok. “Öneri üret” yanıtı anahtar sözcüklere göre (yerel AI açıksa onunla) inceler. "
                              "Öneri firmanın durumunu kendiliğinden değiştirmez; karar senindir.")
            self.d_docs.clear(); self.d_deadline.clear(); self.d_amount.clear()
            self.d_cat.setCurrentIndex(self.d_cat.findData("auto_reply" if m["kind"] == "auto_reply" else "other"))
        if m["user_category"]:
            self.d_cat.setCurrentIndex(self.d_cat.findData(m["user_category"]))

    # --- eylemler ---
    def classify(self):
        ids = [i for i in selected_ids(self.table)
               if self.ctx.db.one("SELECT kind FROM messages WHERE id=?", (i,))["kind"] != "dsn"]
        if not ids:
            return warn(self, "Sınıflandırılacak yanıt seçin (teslim hataları AI'ya gönderilmez).")
        s = self.ctx.db.get("ai", {}) or {}
        model = s.get("model")

        def job(db):
            for i in ids:
                ai.classify_message(db, i, model, s.get("url") or ai.DEFAULT_URL, bool(s.get("allow_remote")))
            return len(ids)

        def done(n):
            self._sig = "x"
            self.ctx.status.emit(f"{n} ileti için öneri hazır" + ("" if model else " (AI modeli seçili değil: kural tabanlı)"))
        self.ctx.run(job, done, busy=f"{len(ids)} ileti sınıflandırılıyor…")

    def link(self):
        if not self.current:
            return
        d = PickInstitution(self.ctx, self)
        if d.exec() == QDialog.Accepted and d.chosen():
            tracking.link_message(self.ctx.db, self.current, d.chosen())
            self.ctx.data_changed.emit()

    def apply(self):
        if not self.current:
            return
        db = self.ctx.db
        m = db.one("SELECT * FROM messages WHERE id=?", (self.current,))
        if not m["institution_id"]:
            return warn(self, "Önce iletiyi bir firmaya ilişkilendir.")
        if m["match_strength"] == "weak" and not confirm(
                self, "Bu iletinin firmayla eşleşmesi ZAYIF (kesin değil). Yine de bu firmaya ait sayılsın mı?"):
            return
        cat = self.d_cat.currentData()
        a = json.loads(m["ai_json"]) if m["ai_json"] else {}
        amount = None
        if self.d_amount.text().strip():
            try:
                amount = float(self.d_amount.text().strip().replace(".", "").replace(",", ".")) if "," in self.d_amount.text() \
                    else float(self.d_amount.text().strip())
            except ValueError:
                return warn(self, "Tutar sayı olmalı.")
            if not self.d_cur.currentData():
                return warn(self, "Tutar girildiyse para birimini seçin.")
        evidence = a.get("evidence", "")
        if cat == "support_confirmed":
            new_text = strip_quoted(m["body_text"])[:1500]
            if not show_text(self, "Açık destek onayı — kanıtı doğrulayın",
                             "Bu yanıtı 'AÇIK DESTEK ONAYI' olarak işaretlemek üzeresiniz.\n\n"
                             "Belge isteği, 'başvurunuz alındı' veya bilgi teyidi destek onayı DEĞİLDİR.\n\n"
                             f"AI kanıtı: {('“' + evidence + '”') if evidence else '(doğrulanmış kanıt yok)'}\n"
                             f"Tutar: {f'{amount:g} {self.d_cur.currentData()}' if amount else 'belirtilmedi'}\n\n"
                             f"--- Yanıtın (alıntı hariç) metni ---\n{new_text}",
                             ok_text="Evet, açık destek taahhüdü var"):
                return
        ai.apply_decision(db, self.current, cat,
                          documents=[x.strip() for x in self.d_docs.text().split(",") if x.strip()],
                          deadline=self.d_deadline.text().strip() or None, amount=amount,
                          currency=self.d_cur.currentData(), frequency=self.d_freq.currentData(), evidence=evidence)
        if m["match_strength"] == "weak":
            db.x("UPDATE messages SET match_strength='manual', match_method='Kullanıcı doğruladı' WHERE id=?", (self.current,))
        self.ctx.data_changed.emit()

    def reply_draft(self):
        if not self.current:
            return
        db = self.ctx.db
        m = db.one("SELECT * FROM messages WHERE id=?", (self.current,))
        if not m["institution_id"] or m["kind"] == "dsn":
            return warn(self, "Yanıt taslağı için firmaya ilişkilendirilmiş bir insan yanıtı seç.")
        inst = db.one("SELECT * FROM institutions WHERE id=?", (m["institution_id"],))
        prev = m["subject"]
        while prev.lower().startswith(("re:", "ynt:")):
            prev = prev.split(":", 1)[1].strip()
        did = compose.create_draft(db, inst["id"], kind="reply", reply_to_message_id=m["message_id"] or None, prev_subject=prev)
        if normalize_email(m["from_addr"]) != inst["email_norm"]:
            compose.update_draft(db, did, to_email=m["from_addr"])
        self.ctx.data_changed.emit()
        info(self, "Yanıt taslağı oluşturuldu. Taslaklar ekranında metni tamamlayıp onaylayın; onaysız gönderilmez.")
        self.main.goto("drafts")

    def import_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Yanıt dosyaları", str(self.ctx.paths.root), "Posta dosyaları (*.eml *.mbox)")
        if not files:
            return
        paths, account = self.ctx.paths, self.ctx.from_email()

        def job(db):
            out = []
            emls = [Path(x) for x in files if x.lower().endswith(".eml")]
            for x in files:
                if x.lower().endswith(".mbox"):
                    out.append(tracking.import_mbox(db, paths, Path(x), account).summary())
            if emls:
                out.append(tracking.import_eml_files(db, paths, emls, account).summary())
            return "\n".join(out)
        self.ctx.run(job, lambda s: show_text(self, "İçe aktarma sonucu", s), busy="Yanıtlar içe aktarılıyor…")

    def load_demo(self):
        db, n = self.ctx.db, 0
        if not db.one("SELECT 1 FROM outbox WHERE state='accepted'"):
            return warn(self, "Önce demo listesinden birkaç ileti gönderin (sahte SMTP); yanıtlar onlara bağlanır.")
        for raw in demo.demo_replies(db, self.ctx.from_email()):
            _id, created = tracking.store_message(db, self.ctx.paths, raw, source="demo", account=self.ctx.from_email(),
                                                  direction="in")
            n += 1 if created else 0
        info(self, f"{n} sahte yanıt yüklendi (tekrar basarsanız mükerrer kayıt oluşmaz).")
        self.ctx.data_changed.emit()
