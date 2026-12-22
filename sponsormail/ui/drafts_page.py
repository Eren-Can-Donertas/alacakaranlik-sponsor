"""Taslaklar ekranı: düzenleme, AI ile yazma, karşılaştırma, tekli/toplu onay, kuyruğa ekleme."""
from __future__ import annotations

import difflib
import html
import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget)

from .. import ai, compose, sendqueue as sq
from ..db import SEND_STATUS
from ..team import get_team
from ..timeutil import display
from .common import (Ctx, FlowLayout, apply_filter, ask_unsaved, confirm, danger, fill_table, human_size, info,
                     make_table, scroll_wrap, selected_ids, show_text, warn)

KIND_TR = {"first": "İlk mail", "reminder": "Hatırlatma", "reply": "Yanıt"}
ATT_KINDS = [("proje", "Proje dosyası"), ("rapor", "Teknik rapor"), ("sunum", "Sunum"), ("talep", "Talep listesi / BOM"),
             ("diger", "Diğer")]


class DraftsPage(QWidget):
    def __init__(self, ctx: Ctx, main):
        super().__init__()
        self.ctx, self.main, self.current, self._loading = ctx, main, None, False
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.filter = QComboBox()
        self.filter.addItem("Açık taslaklar (taslak / inceleme / onaylı)", "open")
        self.filter.addItem("Tümü", "all")
        for k in ("draft", "needs_review", "approved", "queued", "accepted", "cancelled"):
            self.filter.addItem(SEND_STATUS[k], k)
        self.filter.currentIndexChanged.connect(self.refresh)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Ara…")
        self.search.textChanged.connect(lambda t: apply_filter(self.table, t))
        top.addWidget(QLabel("Göster:"))
        top.addWidget(self.filter)
        top.addWidget(self.search, 1)
        lay.addLayout(top)
        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.table = make_table(["Firma", "Alıcı", "Tür", "Konu", "Gönderim durumu", "Ek", "Kaynak", "Not"])
        self.table.itemSelectionChanged.connect(self.on_select)
        lv.addWidget(self.table, 1)
        g_w = QWidget()
        g = FlowLayout(g_w)
        self.ai_enabled = bool(os.environ.get("SPONSORMAIL_AI") or (ctx.db.get("ai", {}) or {}).get("model"))
        for text, fn, tip in (
                *([("Seçilenleri AI ile yaz", self.ai_selected, "Yerel modelle yeniden yazar; onay gerektirir, göndermez.")]
                  if self.ai_enabled else []),
                ("Seçilenleri önizle ve ONAYLA", self.approve_selected, "Hepsini tek pencerede gösterir, tek onay alır."),
                ("Onaylıları KUYRUĞA ekle", self.enqueue_selected, "Seçili onaylı taslakları gönderim kuyruğuna alır."),
                ("Onayı kaldır", self.unapprove_selected, ""), ("Sil", self.delete_selected, "")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            g.addWidget(b)
        lv.addWidget(g_w)
        self.table.setMinimumWidth(260)
        split.setChildrenCollapsible(False)
        split.addWidget(left)
        ed = scroll_wrap(self._editor())
        split.addWidget(ed)
        split.setSizes([640, 620])
        lay.addWidget(split, 1)

    def _editor(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.head = QLabel("Bir taslak seçin")
        self.head.setWordWrap(True)
        v.addWidget(self.head)
        form = QFormLayout()
        self.e_to = QLineEdit()
        self.e_subject = QLineEdit()
        self.e_cc = QLabel()
        self.e_cc.setToolTip("Takımın ortak adresi her maile otomatik eklenir (Ayarlar > Takım).")
        form.addRow("Alıcı:", self.e_to)
        form.addRow("CC:", self.e_cc)
        form.addRow("Konu:", self.e_subject)
        v.addLayout(form)
        self.e_body = QPlainTextEdit()
        self.e_body.setMinimumHeight(180)
        v.addWidget(self.e_body, 1)
        v.addWidget(QLabel("<b>Ekler</b> — yalnız işaretli dosyalar bu maile eklenir (ör. kurumsal proje dosyası PDF)"))
        self.atts = QListWidget()
        self.atts.setMinimumHeight(56)
        self.atts.setMaximumHeight(110)
        v.addWidget(self.atts)
        ah_w = QWidget()
        ah = FlowLayout(ah_w)
        self.att_kind = QComboBox()
        for k, s in ATT_KINDS:
            self.att_kind.addItem(s, k)
        add = QPushButton("Dosya ekle…")
        add.clicked.connect(self.add_file)
        ah.addWidget(self.att_kind)
        ah.addWidget(add)
        v.addWidget(ah_w)
        self.state = QLabel()
        self.state.setWordWrap(True)
        v.addWidget(self.state)
        b_w = QWidget()
        b = FlowLayout(b_w)
        self.buttons = []
        for text, fn, tip in (
                ("Kaydet", self.save, "Onaylı taslakta değişiklik onayı geçersiz kılar."),
                *([("AI ile yaz", self.ai_current, "Yerel modele yalnız profil ve bu satırın bilgileri verilir.")]
                  if getattr(self, "ai_enabled", False) else []),
                ("Değişiklikleri karşılaştır", self.diff, "Önceki sürümle farkı gösterir."),
                ("Onayla", self.approve_current, "Şu anki alıcı/konu/gövde/ekleri dondurur."),
                ("Olduğu gibi gönder", self.send_as_is, "Metni AI'ya vermeden aynen onaylar ve kuyruğa ekler.")):
            x = QPushButton(text)
            x.setToolTip(tip)
            x.clicked.connect(fn)
            b.addWidget(x)
            self.buttons.append(x)
            if text == "Değişiklikleri karşılaştır":
                self.diff_btn = x
        v.addWidget(b_w)
        return w

    # --- veri ---
    def refresh(self):
        db = self.ctx.db
        mode = self.filter.currentData()
        rows = []
        for d in db.q("SELECT d.*, i.name AS iname, (SELECT COUNT(*) FROM draft_attachments a WHERE a.draft_id=d.id) AS natt "
                      "FROM drafts d JOIN institutions i ON i.id=d.institution_id ORDER BY d.id DESC"):
            if mode == "open" and d["send_status"] not in ("draft", "needs_review", "approved"):
                continue
            if mode not in ("open", "all") and d["send_status"] != mode:
                continue
            rows.append((d["id"], [d["iname"] or "(adı bilinmiyor)", d["to_email"], KIND_TR.get(d["kind"], d["kind"]),
                                   d["subject"], SEND_STATUS.get(d["send_status"], d["send_status"]),
                                   (d["natt"] or "", d["natt"]), {"template": "Şablon", "ai": "AI", "manual": "Elle"}[d["source"]],
                                   d["review_note"] or ""]))
        fill_table(self.table, rows, [170, 170, 80, 220, 130, 30, 60])
        apply_filter(self.table, self.search.text())
        if self.current and not db.one("SELECT 1 FROM drafts WHERE id=?", (self.current,)):
            self.current = None
        self.load_editor()

    def on_select(self):
        ids = selected_ids(self.table)
        new = ids[0] if len(ids) == 1 else None
        if new != self.current:
            if self.is_dirty() and not self.confirm_leave():
                keep = self.current
                self.table.blockSignals(True)
                self.table.clearSelection()
                for r in range(self.table.rowCount()):
                    it = self.table.item(r, 0)
                    if it is not None and it.data(Qt.UserRole) == keep:
                        self.table.selectRow(r)
                        break
                self.table.blockSignals(False)
                return
            self.current = new
            self.load_editor()

    # --- kaydedilmemiş değişiklik koruması ---
    def _editor_state(self):
        return (self.e_to.text(), self.e_subject.text(), self.e_body.toPlainText(), tuple(sorted(self._checked_atts())))

    def is_dirty(self) -> bool:
        return getattr(self, "_loaded_state", None) is not None and self._editor_state() != self._loaded_state

    def confirm_leave(self) -> bool:
        if not self.is_dirty():
            return True
        ans = ask_unsaved(self, "Açık taslakta kaydedilmemiş değişiklikler var (alıcı, konu, metin veya ekler).")
        if ans == "save":
            return self.save()
        if ans == "discard":
            self._loaded_state = None
            self._sig = "x"
            return True
        return False

    def load_editor(self, force=False):
        db = self.ctx.db
        d = db.one("SELECT d.*, i.name AS iname FROM drafts d JOIN institutions i ON i.id=d.institution_id WHERE d.id=?",
                   (self.current,)) if self.current else None
        # kullanıcının kaydedilmemiş düzenlemesini arka plan yenilemeleri ezmesin
        sig = (d["id"], d["updated_at"], d["send_status"], d["approved_hash"], d["review_note"]) if d else None
        if not force and sig == getattr(self, "_sig", "x"):
            return
        if not force and d is not None and self.is_dirty() and getattr(self, "_loaded_id", None) == d["id"]:
            return                     # kullanıcı bu taslağı düzenliyor: arka plan yenilemesi üstüne yazmasın
        self._sig = sig
        locked = bool(d) and d["send_status"] in compose.LOCKED_STATES
        for w in (self.e_to, self.e_subject, self.e_body, self.atts, *self.buttons):
            w.setEnabled(bool(d) and not locked)
        self.diff_btn.setEnabled(bool(d))
        self.atts.clear()
        if not d:
            self.head.setText("Bir taslak seçin. Çoklu seçimle toplu onay/kuyruk işlemleri yapılır.")
            self.e_to.clear(); self.e_subject.clear(); self.e_body.clear(); self.state.clear(); self.e_cc.clear()
            self._loaded_state, self._loaded_id = None, None
            return
        self.head.setText(f"<b>{d['iname'] or '(adı bilinmiyor)'}</b> — {KIND_TR.get(d['kind'])} ({d['language'].upper()})")
        self.e_to.setText(d["to_email"])
        snap_cc = compose.team_cc(self.ctx.db, d["to_email"])
        self.e_cc.setText(", ".join(snap_cc) or "— (takım adresi tanımlı değil)")
        self.e_subject.setText(d["subject"])
        self.e_body.setPlainText(d["body"])
        chosen = {a["id"] for a in compose.draft_attachments(db, d["id"])}
        for a in db.q("SELECT * FROM attachments ORDER BY kind, filename"):
            _p, err = compose.check_attachment(self.ctx.paths, a["rel_path"], a["sha256"])
            it = QListWidgetItem(f"{a['filename']}  ({human_size(a['size'])}, {dict(ATT_KINDS).get(a['kind'], a['kind'])})"
                                 + (f"  — SORUN: {err}" if err else ""))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if a["id"] in chosen else Qt.Unchecked)
            it.setData(Qt.UserRole, a["id"])
            self.atts.addItem(it)
        st = SEND_STATUS.get(d["send_status"], d["send_status"])
        txt = f"Gönderim durumu: <b>{st}</b>"
        if d["approved_at"]:
            txt += f" — taslak onayı: {display(d['approved_at'])} (bu SENİN onayındır; firmanın sponsorluk onayı değildir)"
        if d["review_note"]:
            txt += f"<br><span style='color:{danger()}'>{html.escape(d['review_note'])}</span>"
        if locked:
            txt += "<br>Kuyruktaki/gönderilmiş taslak düzenlenemez."
        self.state.setText(txt)
        self._loaded_state, self._loaded_id = self._editor_state(), d["id"]

    def _checked_atts(self) -> list[int]:
        return [self.atts.item(i).data(Qt.UserRole) for i in range(self.atts.count())
                if self.atts.item(i).checkState() == Qt.Checked]

    def save(self, quiet=False) -> bool:
        if not self.current:
            return False
        try:
            dropped = compose.update_draft(self.ctx.db, self.current, subject=self.e_subject.text().strip(),
                                           body=self.e_body.toPlainText(), to_email=self.e_to.text(),
                                           attachment_ids=self._checked_atts())
        except ValueError as e:
            warn(self, str(e))
            return False
        d = self.ctx.db.one("SELECT source, base_body, body FROM drafts WHERE id=?", (self.current,))
        if d["source"] == "template" and d["body"] != d["base_body"]:
            self.ctx.db.x("UPDATE drafts SET source='manual' WHERE id=?", (self.current,))
        if dropped and not quiet:
            info(self, "İçerik değiştiği için bu taslağın onayı geçersiz oldu. Yeniden onaylamanız gerekir.")
        self._loaded_state = None
        self.ctx.status.emit("Taslak kaydedildi")
        self.ctx.data_changed.emit()
        return True

    def add_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Ek dosyası seç (ör. proje dosyası PDF)", str(Path.home()))
        if not f:
            return
        try:
            compose.add_attachment(self.ctx.db, self.ctx.paths, Path(f), self.att_kind.currentData())
        except Exception as e:
            return warn(self, str(e))
        for did in [r["id"] for r in self.ctx.db.q("SELECT id FROM drafts WHERE approved_hash IS NOT NULL "
                                                    "AND send_status='approved'")]:
            compose.revalidate_approval(self.ctx.db, did)
        keep = (self.e_to.text(), self.e_subject.text(), self.e_body.toPlainText(), set(self._checked_atts()))
        self.load_editor(force=True)
        self.e_to.setText(keep[0]); self.e_subject.setText(keep[1]); self.e_body.setPlainText(keep[2])
        for i in range(self.atts.count()):
            if self.atts.item(i).data(Qt.UserRole) in keep[3]:
                self.atts.item(i).setCheckState(Qt.Checked)

    def diff(self):
        d = self.ctx.db.one("SELECT * FROM drafts WHERE id=?", (self.current,)) if self.current else None
        if not d:
            return
        old = (f"Konu: {d['base_subject'] or ''}\n\n{d['base_body'] or ''}").splitlines()
        new = (f"Konu: {self.e_subject.text()}\n\n{self.e_body.toPlainText()}").splitlines()
        if old == new:
            return info(self, "Önceki sürümle fark yok.")
        out = ["<pre style='font-family:monospace;white-space:pre-wrap'>"]
        for ln in difflib.ndiff(old, new):
            if ln.startswith("? "):
                continue
            esc = html.escape(ln[2:])
            if ln.startswith("- "):
                out.append(f"<span style='background:#f8d7da;color:#58151c'>− {esc}</span>")
            elif ln.startswith("+ "):
                out.append(f"<span style='background:#d1e7dd;color:#0a3622'>+ {esc}</span>")
            else:
                out.append(f"  {esc}")
        out.append("</pre>")
        show_text(self, "Değişiklik karşılaştırması (kırmızı: önceki, yeşil: şimdiki)", "\n".join(out), html=True)

    # --- AI ---
    def _ai_settings(self):
        s = self.ctx.db.get("ai", {}) or {}
        if not s.get("model"):
            warn(self, "AI modeli seçilmemiş. Ayarlar > Yerel AI bölümünden mevcut Ollama modellerinden birini seçin.\n"
                       "AI olmadan da şablon + elle düzenleme ile devam edebilirsiniz.")
            return None
        return s

    def ai_current(self):
        if self.current and self.save(quiet=True):
            self._ai([self.current])

    def ai_selected(self):
        ids = selected_ids(self.table)
        if ids:
            self._ai(ids)

    def _ai(self, ids: list[int]):
        s = self._ai_settings()
        if not s:
            return

        def job(db):
            ok, errs = 0, []
            for did in ids:
                d = db.one("SELECT * FROM drafts WHERE id=?", (did,))
                inst = db.one("SELECT * FROM institutions WHERE id=?", (d["institution_id"],))
                if d["send_status"] in compose.LOCKED_STATES:
                    errs.append(f"{inst['name']}: kuyrukta/gönderilmiş")
                    continue
                try:
                    subj, body = ai.generate_draft(db, inst, d["language"], d["kind"], s["model"],
                                                   s.get("url") or ai.DEFAULT_URL,
                                                   bool(compose.draft_attachments(db, did)), bool(s.get("allow_remote")))
                    if d["kind"] == "reply":
                        subj = d["subject"]
                    compose.update_draft(db, did, subject=subj, body=body, source="ai", keep_base=False)
                    ok += 1
                except (ai.AIError, ValueError) as e:
                    errs.append(f"{inst['name'] or inst['email']}: {e}")
            return ok, errs

        def done(res):
            ok, errs = res
            self.current_reload()
            msg = f"{ok} taslak AI ile yazıldı. Hiçbiri onaylanmadı veya gönderilmedi; önizleyip onaylayın."
            if errs:
                msg += "\n\nDeğiştirilmeyenler (mevcut metin korundu):\n" + "\n".join(errs)
            show_text(self, "AI ile taslak", msg)
        self.ctx.run(job, done, busy=f"Yerel AI {len(ids)} taslak yazıyor…")

    def current_reload(self):
        self.refresh()

    # --- onay / kuyruk ---
    def approve_current(self):
        if not self.current or not self.save(quiet=True):
            return
        err = compose.approve_draft(self.ctx.db, self.ctx.paths, self.current)
        self.ctx.data_changed.emit()
        if err:
            warn(self, "Onaylanamadı: " + err)

    def approve_selected(self):
        ids = selected_ids(self.table)
        if not ids:
            return
        db = self.ctx.db
        parts = []
        for did in ids:
            d = db.one("SELECT d.*, i.name AS iname FROM drafts d JOIN institutions i ON i.id=d.institution_id WHERE d.id=?", (did,))
            if d["send_status"] in compose.LOCKED_STATES:
                continue
            atts = compose.draft_attachments(db, did)
            cc = ", ".join(compose.team_cc(db, d["to_email"])) or "(yok)"
            parts.append(f"{'=' * 78}\nFİRMA : {d['iname']}\nALICI : {d['to_email']}\nCC    : {cc}\nKONU  : {d['subject']}\n"
                         f"EKLER : {', '.join(f'{a['filename']} ({human_size(a['size'])})' for a in atts) or '(yok)'}\n"
                         f"{'-' * 78}\n{d['body']}\n")
        if not parts:
            return
        if not show_text(self, f"{len(parts)} taslağın önizlemesi", "\n".join(parts), ok_text=f"{len(parts)} taslağın HEPSİNİ onayla"):
            return
        ok, errs = 0, []
        for did in ids:
            d = db.one("SELECT d.send_status, d.to_email FROM drafts d WHERE d.id=?", (did,))
            if d["send_status"] in compose.LOCKED_STATES:
                continue
            e = compose.approve_draft(db, self.ctx.paths, did)
            if e:
                errs.append(f"{d['to_email']}: {e}")
            else:
                ok += 1
        self.ctx.data_changed.emit()
        if errs:
            show_text(self, "Onay sonucu", f"{ok} taslak onaylandı.\n\nOnaylanamayanlar (inceleme gerekli):\n" + "\n".join(errs))
        else:
            self.ctx.status.emit(f"{ok} taslak onaylandı")

    def enqueue_selected(self, ids=None):
        ids = ids or selected_ids(self.table)
        ids = [i for i in ids if self.ctx.db.one("SELECT send_status FROM drafts WHERE id=?", (i,))["send_status"] == "approved"]
        if not ids:
            return warn(self, "Seçimde onaylı taslak yok. Önce önizleyip onaylayın.")
        frm = self.ctx.from_email()
        if not frm:
            warn(self, "Gönderen adresi tanımlı değil. Ayarlar > Posta hesabı ekranında e-posta adresini gir.")
            return self.main.goto("settings")
        ok, errs = sq.enqueue(self.ctx.db, self.ctx.paths, ids, frm)
        self.ctx.data_changed.emit()
        if errs:
            show_text(self, "Kuyruğa ekleme", f"{ok} ileti kuyruğa eklendi.\n\nEklenemeyenler:\n" + "\n".join(errs))
        if ok:
            self.main.goto("queue")

    def send_as_is(self):
        if not self.current or not self.save(quiet=True):
            return
        err = compose.approve_draft(self.ctx.db, self.ctx.paths, self.current)
        self.ctx.data_changed.emit()
        if err:
            return warn(self, "Gönderilemez: " + err)
        self.enqueue_selected([self.current])

    def unapprove_selected(self):
        for did in selected_ids(self.table):
            compose.unapprove_draft(self.ctx.db, did)
        self.ctx.data_changed.emit()

    def delete_selected(self):
        ids = selected_ids(self.table)
        if not ids or not confirm(self, f"{len(ids)} taslak silinsin mi? (Kuyruğa girmiş olanlar silinmez.)"):
            return
        for did in ids:
            try:
                compose.delete_draft(self.ctx.db, did)
            except ValueError:
                pass
        self.current = None
        self.ctx.data_changed.emit()
