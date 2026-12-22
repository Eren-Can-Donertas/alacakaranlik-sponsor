"""Firmalar ekranı: filtrelenebilir tablo, yan panel, liste/geçmiş içe aktarma, dışa aktarma."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
                               QPushButton, QScrollArea, QSplitter, QVBoxLayout, QWidget)

from .. import compose, institutions as im, tracking
from ..ai import CURRENCIES, FREQUENCIES
from ..db import APP_STATUS, SEND_STATUS, get_profile
from ..timeutil import display, now_iso, parse_user_date
from .common import (Ctx, FlowLayout, apply_filter, ask_unsaved, confirm, fill_table, info, make_table, muted_css,
                     scroll_wrap, selected_ids, show_text, warn)

FILTERS = [("new", "Yazılacaklar (henüz mail atılmamış)"), ("all", "Tümü"), ("awaiting", "Yanıt bekleyenler"),
           ("replied", "Yeni yanıtı olanlar"), ("dup", "Tekrar incelemesi gerekenler"),
           ("addr", "E-postası olmayan / sorunlu"), ("other", "Başkasına atanmış"),
           ("contacted", "Daha önce yazılmış / kapanmış")]


class ImportDialog(QDialog):
    """CSV/XLSX: sayfa seçimi, kolon eşleme, 'kimin firmaları' filtresi, önizleme."""

    def __init__(self, ctx: Ctx, path: Path, status_mode: bool, parent=None):
        super().__init__(parent)
        self.ctx, self.path, self.status_mode = ctx, path, status_mode
        self.setWindowTitle(("Durum listesi" if status_mode else "Sponsor listesi") + f" içe aktar — {path.name}")
        self.resize(1080, 700)
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.sheet = QComboBox()
        sheets = im.list_sheets(path)
        self.sheet.addItems(sheets)
        guess = im.guess_sheet(path) if len(sheets) > 1 else None
        if guess:
            self.sheet.setCurrentText(guess)
        self.sheet.setVisible(bool(sheets))
        self.sheet_label = QLabel("Excel sayfası:")
        self.sheet_label.setVisible(bool(sheets))
        top.addWidget(self.sheet_label)
        top.addWidget(self.sheet)
        top.addWidget(QLabel("Kimin firmaları:"))
        self.who = QComboBox()
        self.who.setMinimumWidth(260)
        self.who.currentIndexChanged.connect(self.refresh_preview)
        top.addWidget(self.who, 1)
        top.addWidget(QLabel("Kampanya:"))
        self.campaign = QLineEdit(get_profile(ctx.db).get("campaign", ""))
        top.addWidget(self.campaign)
        lay.addLayout(top)
        self.who_note = QLabel()
        self.who_note.setWordWrap(True)
        lay.addWidget(self.who_note)
        box = QGroupBox("Kolon eşleme — otomatik bulunur; yanlışsa düzelt (eksik kolonlar sorun değildir)")
        self.form = QFormLayout(box)
        self.combos: dict[str, QComboBox] = {}
        for fld, label in im.FIELDS.items():
            cb = QComboBox()
            self.combos[fld] = cb
            cb.currentIndexChanged.connect(self._mapping_changed)
            self.form.addRow(label + ":", cb)
        sc = QScrollArea()
        sc.setWidget(box)
        sc.setWidgetResizable(True)
        sc.setMaximumHeight(210)
        lay.addWidget(sc)
        self.note = QLabel()
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.table = make_table(["Satır", "Firma", "E-posta", "Sorumlu", "Somut talep", "Durum", "Sorun / uyarı"],
                                multi=False)
        lay.addWidget(self.table, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("İçe aktar")
        bb.button(QDialogButtonBox.Cancel).setText("Vazgeç")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.sheet.currentIndexChanged.connect(self.load)
        self.headers, self.data = [], []
        self.load()

    def load(self):
        try:
            self.headers, self.data = im.read_table(self.path, self.sheet.currentText() or None)
        except Exception as e:
            self.headers, self.data = [], []
            self.note.setText(f"Dosya okunamadı: {e}")
        guess = im.guess_mapping(self.headers)
        for fld, cb in self.combos.items():
            cb.blockSignals(True)
            cb.clear()
            cb.addItem("— yok —", None)
            for i, h in enumerate(self.headers):
                cb.addItem(h or f"(kolon {i + 1})", i)
            if fld in guess:
                cb.setCurrentIndex(guess[fld] + 1)
            cb.blockSignals(False)
        self._fill_who()

    def _mapping_changed(self):
        self._fill_who()

    def _fill_who(self):
        """'Kimin firmaları' seçenekleri: listedeki sorumlu adları; varsayılan, adıma uyan."""
        me = get_profile(self.ctx.db).get("full_name", "")
        m = self.mapping()
        people = im.assignees_in(self.data, m) if "assignee" in m else []
        self.who.blockSignals(True)
        self.who.clear()
        mine = None
        for name, n in people:
            self.who.addItem(f"{name}  ({n} firma)" + ("  ← sen" if im.assignee_matches(name, me) else ""), name)
            if mine is None and im.assignee_matches(name, me):
                mine = self.who.count() - 1
        unassigned = sum(1 for r in self.data if "assignee" in m and not str(r[m["assignee"]]).strip()
                         and (str(r[m["name"]]).strip() if "name" in m else True))
        if "assignee" in m:
            self.who.addItem(f"Sorumlusu boş olanlar ({unassigned} firma)", "")
        self.who.addItem("Hepsi (filtre yok)", None)
        if mine is not None:
            self.who.setCurrentIndex(mine)
        else:
            self.who.setCurrentIndex(self.who.count() - 1)
        self.who.blockSignals(False)
        if "assignee" not in m:
            self.who_note.setText("Listede Sorumlu / Görevli ekip üyesi kolonu yok; tüm firmalar alınacak.")
            self.who_note.setStyleSheet("")
        elif mine is None:
            self.who_note.setText(f"<b>Bu listede sana ('{me or 'adın girilmemiş'}') atanmış firma bulunamadı.</b> "
                                  "Hepsini alırsan başka bir takım arkadaşına atanmış firmalar da gelir; onlara "
                                  "mail atmak uygulama tarafından engellenir. Koordinatörden sana firma atamasını iste "
                                  "ya da Ayarlar > Ben ekranında adının listedekiyle aynı yazıldığını kontrol et.")
            self.who_note.setStyleSheet("background:#fff3cd;color:#664d03;padding:6px;border-radius:4px;")
        else:
            self.who_note.setText("Yalnız sana atanmış firmalar alınacak. Aynı firmaya iki kişi yazmasın diye "
                                  "başkalarına atanmış firmalar alınmaz.")
            self.who_note.setStyleSheet("background:#d1e7dd;color:#0a3622;padding:6px;border-radius:4px;")
        self.refresh_preview()

    def mapping(self) -> dict[str, int]:
        return {f: cb.currentData() for f, cb in self.combos.items() if cb.currentData() is not None}

    def only_assignee(self):
        return self.who.currentData() if self.who.count() else None

    def refresh_preview(self):
        rows = im.preview_rows(self.headers, self.data, self.mapping(), only_assignee=self.only_assignee())
        fill_table(self.table, [(r["row"], [(r["row"], r["row"]), r["name"], r["email"], r["assignee"], r["request"],
                                             r["status"], r["problems"]]) for r in rows], [50, 220, 200, 90, 260, 110])
        bad = sum(1 for r in rows if r["problems"])
        noaddr = sum(1 for r in rows if not r["email"])
        self.note.setText(f"Seçime uyan {len(rows)} firma (önizlemede en çok 300 gösterilir); {noaddr} tanesinin e-postası "
                          f"yok, {bad} satırda uyarı var. Kaynak dosya değiştirilmez; şüpheli adresler düzeltilmez, "
                          "yalnız işaretlenir.")


class InstitutionsPage(QWidget):
    def __init__(self, ctx: Ctx, main):
        super().__init__()
        self.ctx, self.main, self.current = ctx, main, None
        self._loaded_state = None
        lay = QVBoxLayout(self)
        bar_w = QWidget()
        bar = FlowLayout(bar_w)
        for text, fn, tip in (
                ("Listeyi yükle (Excel/CSV)…", lambda: self.import_list(False),
                 "Ortak sponsor listesini aç; sana atanmış firmalar eklenir."),
                ("Listeyi güncelle…", lambda: self.import_list(True),
                 "Listenin yeni sürümünden mevcut firmaların durumunu, sorumlusunu ve talebini günceller."),
                ("Durumumu dışa aktar…", self.export,
                 "Kime ne zaman yazdığını ve yanıt durumlarını Excel olarak kaydet (koordinatöre göndermek için)."),
                ("Eski mailleri içe aktar (.mbox/.eml)…", self.import_history,
                 "Bu uygulamadan önce attığın mailler varsa: aynı firmaya ikinci kez yazmamak için.")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            bar.addWidget(b)
        lay.addWidget(bar_w)
        self.hist = QLabel()
        self.hist.setWordWrap(True)
        self.hist.setStyleSheet(muted_css())
        lay.addWidget(self.hist)
        fbar = QHBoxLayout()
        self.filter = QComboBox()
        for k, v in FILTERS:
            self.filter.addItem(v, k)
        for k, v in APP_STATUS.items():
            self.filter.addItem("Durum: " + v, "st:" + k)
        self.filter.currentIndexChanged.connect(self.refresh)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Ara: firma, adres, talep, sorumlu…")
        self.search.textChanged.connect(lambda t: apply_filter(self.table, t))
        self.count = QLabel()
        fbar.addWidget(QLabel("Göster:"))
        fbar.addWidget(self.filter)
        fbar.addWidget(self.search, 1)
        fbar.addWidget(self.count)
        lay.addLayout(fbar)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.table = make_table(["Firma", "E-posta", "Sorumlu", "Durum", "Gönderim", "Son temas", "Takip",
                                 "Öncelik", "Somut talep", "Uyarı / engel"])
        self.table.horizontalHeader().setSortIndicator(7, Qt.AscendingOrder)     # önce P1
        self.table.itemSelectionChanged.connect(self.on_select)
        self.table.setMinimumWidth(280)
        split.addWidget(self.table)
        side = scroll_wrap(self._side_panel())          # küçük ekranda alanlar ezilmez, panel kaydırılır
        split.addWidget(side)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([900, 480])
        lay.addWidget(split, 1)
        act_w = QWidget()
        act = FlowLayout(act_w)
        self.tpl = QComboBox()
        act.addWidget(QLabel("Şablon:"))
        act.addWidget(self.tpl)
        b1 = QPushButton("Seçilenlere İLK MAİL taslağı hazırla")
        b1.clicked.connect(lambda: self.make_drafts("first"))
        b2 = QPushButton("Seçilenlere HATIRLATMA taslağı hazırla")
        b2.clicked.connect(lambda: self.make_drafts("reminder"))
        b3 = QPushButton("Eski alıcılardan firma kaydı oluştur")
        b3.setToolTip("İçe aktarılan eski maillerde yazdığın ama listede olmayan adresler için (ad uydurmadan) kayıt açar.")
        b3.clicked.connect(self.from_history)
        act.addWidget(b1)
        act.addWidget(b2)
        act.addWidget(b3)
        lay.addWidget(act_w)

    # --- yan panel ---
    def _side_panel(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.title = QLabel("Bir firma seçin")
        self.title.setWordWrap(True)
        self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.title)
        self.dup_box = QLabel()
        self.dup_box.setWordWrap(True)
        self.dup_box.setStyleSheet("background:#fff3cd;color:#664d03;padding:6px;border-radius:4px;")
        self.dup_btn = QPushButton("İnceledim, bu kayıt ayrıca yazılabilir")
        self.dup_btn.clicked.connect(self.clear_dup)
        v.addWidget(self.dup_box)
        v.addWidget(self.dup_btn)
        form = QFormLayout()
        self.f_status = QComboBox()
        for k, s in APP_STATUS.items():
            self.f_status.addItem(s, k)
        self.f_contact = QLineEdit()
        self.f_email = QLineEdit()
        self.f_lang = QComboBox()
        self.f_lang.addItem("Türkçe", "tr")
        self.f_lang.addItem("İngilizce", "en")
        self.f_follow = QLineEdit()
        self.f_follow.setPlaceholderText("GG.AA.YYYY")
        self.f_deadline = QLineEdit()
        self.f_deadline.setPlaceholderText("GG.AA.YYYY")
        self.f_pledge = QLineEdit()
        self.f_pledge.setPlaceholderText("belirtilmedi")
        self.f_pcur = QComboBox()
        self.f_pfreq = QComboBox()
        self.f_recv = QLineEdit()
        self.f_recv.setPlaceholderText("ödeme alınmadı")
        self.f_rcur = QComboBox()
        for cb in (self.f_pcur, self.f_rcur):
            cb.addItem("—", None)
            for c in CURRENCIES:
                cb.addItem(c, c)
        self.f_pfreq.addItem("—", None)
        for k, s in FREQUENCIES.items():
            self.f_pfreq.addItem(s, k)
        self.f_assignee = QLineEdit()
        self.f_assignee.setPlaceholderText("boş: kimseye atanmamış")
        form.addRow("Durum:", self.f_status)
        form.addRow("Sorumlu:", self.f_assignee)
        form.addRow("Yetkili adı:", self.f_contact)
        form.addRow("E-posta:", self.f_email)
        form.addRow("Dil:", self.f_lang)
        form.addRow("Takip tarihi:", self.f_follow)
        form.addRow("Son tarih:", self.f_deadline)
        h1 = QHBoxLayout()
        h1.addWidget(self.f_pledge)
        h1.addWidget(self.f_pcur)
        h1.addWidget(self.f_pfreq)
        form.addRow("Sponsorluk SÖZÜ:", h1)
        h2 = QHBoxLayout()
        h2.addWidget(self.f_recv)
        h2.addWidget(self.f_rcur)
        form.addRow("ALINAN destek:", h2)
        v.addLayout(form)
        lt = QLabel("<b>Somut talep</b> — ilk mailde \"Sizinle özellikle şu konuda iş birliği yapmak isteriz:\" "
                    "cümlesinden sonra yazılır (boşsa ekibin genel ihtiyacı yazılır)")
        lt.setWordWrap(True)
        v.addWidget(lt)
        self.f_request = QPlainTextEdit()
        self.f_request.setMinimumHeight(56)
        self.f_request.setMaximumHeight(110)
        v.addWidget(self.f_request)
        _l = QLabel("<b>Not</b>")
        _l.setWordWrap(True)
        v.addWidget(_l)
        self.f_note = QPlainTextEdit()
        self.f_note.setPlaceholderText("Bu firmayla ilgili notların (Kaydet'e basınca kaydedilir)")
        self.f_note.setMinimumHeight(64)
        self.f_note.setMaximumHeight(130)
        v.addWidget(self.f_note)
        sh = QHBoxLayout()
        save = QPushButton("Kaydet")
        save.setMinimumHeight(30)
        save.clicked.connect(self.save)
        self.save_btn = save
        self.saved_lbl = QLabel("")
        self.saved_lbl.setWordWrap(True)
        sh.addWidget(save, 1)
        sh.addWidget(self.saved_lbl, 1)
        v.addLayout(sh)
        _l = QLabel("<b>Belge / son tarih görevleri</b> (işaretleyince tamamlanır)")
        _l.setWordWrap(True)
        v.addWidget(_l)
        self.tasks = QListWidget()
        self.tasks.setMinimumHeight(60)
        self.tasks.setMaximumHeight(120)
        self.tasks.itemChanged.connect(self.task_toggled)
        v.addWidget(self.tasks)
        _l = QLabel("<b>İletişim geçmişi</b>")
        _l.setWordWrap(True)
        v.addWidget(_l)
        self.history = QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setMinimumHeight(120)
        v.addWidget(self.history, 1)
        for e in (self.f_contact, self.f_email, self.f_assignee, self.f_follow, self.f_deadline, self.f_pledge, self.f_recv):
            e.textEdited.connect(self._edited)
        for e in (self.f_note, self.f_request):
            e.textChanged.connect(self._edited)
        for c in (self.f_status, self.f_lang, self.f_pcur, self.f_pfreq, self.f_rcur):
            c.activated.connect(self._edited)
        return w

    # --- kaydedilmemiş değişiklik koruması ---
    def _field_state(self):
        return (self.f_status.currentData(), self.f_assignee.text(), self.f_contact.text(), self.f_email.text(),
                self.f_lang.currentData(), self.f_follow.text(), self.f_deadline.text(), self.f_pledge.text(),
                self.f_pcur.currentData(), self.f_pfreq.currentData(), self.f_recv.text(), self.f_rcur.currentData(),
                self.f_note.toPlainText(), self.f_request.toPlainText())

    def is_dirty(self) -> bool:
        return self._loaded_state is not None and self._field_state() != self._loaded_state

    def _edited(self, *_):
        if self.is_dirty():
            self.saved_lbl.setText("● Kaydedilmemiş değişiklik var")
            self.saved_lbl.setStyleSheet("font-weight:bold;")
        elif self._loaded_state is not None:
            self.saved_lbl.setText("")

    def confirm_leave(self) -> bool:
        """Kaydedilmemiş değişiklik varsa sorar. Devam edilebilirse True."""
        if not self.is_dirty():
            return True
        name = self.title.text().split("<br>")[0].replace("<b>", "").replace("</b>", "")
        ans = ask_unsaved(self, f"{name} için kaydedilmemiş değişiklikler var (ör. not).")
        if ans == "save":
            return self.save()
        if ans == "discard":
            self._loaded_state = None
            self._sig = "x"
            return True
        return False

    # --- veri ---
    def refresh(self):
        db = self.ctx.db
        st = tracking.history_stats(db)
        parts = [f"{a}: {c} ileti / {n} adres" for a, c, n in st["by_account"]]
        self.hist.setText(
            ("İçe aktarılan geçmiş — " + "; ".join(parts) + (f". Listede olmayan geçmiş alıcı: {st['unlinked']}." if st["unlinked"] else "."))
            if parts else
            "Her mailde takım adresi CC'ye eklenir. Bu uygulamadan önce attığın mailler varsa, aynı firmaya ikinci "
            "kez yazmamak için 'Eski mailleri içe aktar' ile ekleyebilirsin.")
        self.tpl.blockSignals(True)
        cur = self.tpl.currentData()
        self.tpl.clear()
        self.tpl.addItem("Dile göre otomatik", None)
        for t in db.q("SELECT id, name, kind FROM templates ORDER BY kind, language, id"):
            self.tpl.addItem(f"{t['name']}", t["id"])
        if cur:
            self.tpl.setCurrentIndex(max(0, self.tpl.findData(cur)))
        self.tpl.blockSignals(False)
        mode = self.filter.currentData()
        rows = []
        me = get_profile(db).get("full_name", "")
        for r in db.q("SELECT i.*, (SELECT send_status FROM drafts d WHERE d.institution_id=i.id ORDER BY d.id DESC LIMIT 1) "
                      "AS last_send FROM institutions i ORDER BY i.priority = 0, i.priority, i.name"):
            reason = im.sendable_reason(db, r, "first")
            ok_addr = im.validate_email(r["email"])[0] == "ok"
            others = bool((r["assignee"] or "").strip()) and not im.assignee_matches(r["assignee"], me)
            if mode == "new" and (r["app_status"] != "not_sent" or im.is_suppressed(db, r["email_norm"])
                                  or "daha önce gönderim" in reason or others):
                continue
            if mode == "other" and not others:
                continue
            if mode == "awaiting" and (r["app_status"] != "awaiting" or r["has_new_reply"]):
                continue
            if mode == "replied" and not r["has_new_reply"]:
                continue
            if mode == "dup" and r["dup_review"] != "needs_review":
                continue
            if mode == "addr" and ok_addr:
                continue
            if mode == "contacted" and r["app_status"] == "not_sent":
                continue
            if mode.startswith("st:") and r["app_status"] != mode[3:]:
                continue
            warn_txt = "; ".join(x for x in (r["email_warning"], reason if r["app_status"] == "not_sent" else "") if x)
            rows.append((r["id"], [
                r["name"] or "(adı bilinmiyor)", r["email"] or "— yok —", r["assignee"],
                APP_STATUS.get(r["app_status"], r["app_status"]) + (" • YENİ YANIT" if r["has_new_reply"] else ""),
                SEND_STATUS.get(r["last_send"] or "", "—"),
                (display(r["last_contact_at"]), r["last_contact_at"] or ""),
                (display(r["followup_at"], False), r["followup_at"] or ""),
                (f"P{r['priority']}" if r["priority"] else "", r["priority"] or 99), r["request_text"], warn_txt]))
        fill_table(self.table, rows, [230, 200, 80, 150, 110, 110, 80, 55, 260])
        apply_filter(self.table, self.search.text())
        self.count.setText(f"{len(rows)} kayıt")
        self.load_side()

    def on_select(self):
        ids = selected_ids(self.table)
        new = ids[0] if len(ids) == 1 else None
        if new != self.current and self.is_dirty():
            keep = self.current
            if not self.confirm_leave():
                # seçimi değişiklik yapılan firmaya geri al; yazılanlar yerinde kalır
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
        self.load_side()

    def load_side(self):
        db = self.ctx.db
        r = db.one("SELECT * FROM institutions WHERE id=?", (self.current,)) if self.current else None
        sig = (r["id"], r["updated_at"], db.one("SELECT COUNT(*) c FROM institution_events WHERE institution_id=?", (r["id"],))["c"],
               db.one("SELECT COUNT(*) || '/' || COALESCE(SUM(done), 0) c FROM tasks WHERE institution_id=?", (r["id"],))["c"]) if r else None
        if sig == getattr(self, "_sig", "x"):
            return
        if r is not None and self.is_dirty() and getattr(self, "_loaded_id", None) == r["id"]:
            # kullanıcı bu firmada yazıyor: arka planda veri değişse bile yazdıklarının üstüne yazma
            self.saved_lbl.setText("● Kaydedilmemiş değişiklik var (bu sırada firma kaydı başka bir işlemle "
                                   "güncellendi; Kaydet'e basarsan senin yazdıkların geçerli olur)")
            return
        self._sig = sig
        for w in (self.f_status, self.f_assignee, self.f_contact, self.f_email, self.f_lang, self.f_follow,
                  self.f_deadline, self.f_pledge, self.f_pcur, self.f_pfreq, self.f_recv, self.f_rcur, self.f_note,
                  self.f_request):
            w.setEnabled(bool(r))
        self.dup_box.setVisible(bool(r) and r["dup_review"] == "needs_review")
        self.dup_btn.setVisible(bool(r) and r["dup_review"] == "needs_review")
        self.tasks.blockSignals(True)
        self.tasks.clear()
        if not r:
            self.title.setText("Bir firma seçin (çoklu seçimle toplu taslak hazırlanır)")
            self.history.setPlainText("")
            self.tasks.blockSignals(False)
            self._loaded_state, self._loaded_id = None, None
            self.saved_lbl.setText("")
            return
        self.title.setText(f"<b>{r['name'] or '(adı bilinmiyor)'}</b><br>{r['contact_title'] or ''} "
                           f"{('· ' + r['support_type']) if r['support_type'] else ''}"
                           f"{('· ' + r['team_area']) if r['team_area'] else ''}"
                           f"{('<br>Web: ' + r['website']) if r['website'] else ''}"
                           f"{('<br>Tel: ' + r['phone']) if r['phone'] else ''}"
                           f"{('<br>Kaynak: ' + r['source_url']) if r['source_url'] else ''}"
                           f"{('<br>' + r['history_info']) if r['history_info'] else ''}")
        self.dup_box.setText("Olası tekrar: " + (r["dup_reason"] or ""))
        self.f_status.setCurrentIndex(self.f_status.findData(r["app_status"]))
        self.f_contact.setText(r["contact_name"] or "")
        self.f_assignee.setText(r["assignee"] or "")
        self.f_request.setPlainText(r["request_text"] or "")
        self.f_email.setText(r["email"])
        self.f_lang.setCurrentIndex(self.f_lang.findData(r["language"]))
        self.f_follow.setText(display(r["followup_at"], False))
        self.f_deadline.setText(display(r["deadline_at"], False))
        self.f_pledge.setText("" if r["pledge_amount"] is None else f"{r['pledge_amount']:g}")
        self.f_pcur.setCurrentIndex(max(0, self.f_pcur.findData(r["pledge_currency"])))
        self.f_pfreq.setCurrentIndex(max(0, self.f_pfreq.findData(r["pledge_frequency"])))
        self.f_recv.setText("" if r["received_amount"] is None else f"{r['received_amount']:g}")
        self.f_rcur.setCurrentIndex(max(0, self.f_rcur.findData(r["received_currency"])))
        self.f_note.setPlainText(r["note"] or "")
        for t in db.q("SELECT * FROM tasks WHERE institution_id=? ORDER BY done, due_at", (r["id"],)):
            it = QListWidgetItem(t["title"] + (f" — {display(t['due_at'], False)}" if t["due_at"] else ""))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if t["done"] else Qt.Unchecked)
            it.setData(Qt.UserRole, t["id"])
            self.tasks.addItem(it)
        self.tasks.blockSignals(False)
        lines = []
        for m in db.q("SELECT * FROM messages WHERE institution_id=? ORDER BY COALESCE(date_utc, created_at)", (r["id"],)):
            arrow = "→ GİDEN" if m["direction"] == "out" else {"dsn": "← TESLİM HATASI", "auto_reply": "← OTOMATİK YANIT"}.get(m["kind"], "← GELEN")
            lines.append(f"{display(m['date_utc'] or m['created_at'])}  {arrow}  [{m['account'] or m['source']}]  {m['subject']}")
        lines.append("")
        for e in db.q("SELECT * FROM institution_events WHERE institution_id=? ORDER BY id DESC LIMIT 40", (r["id"],)):
            lines.append(f"{display(e['at'])}  {e['text']}")
        self.history.setPlainText("\n".join(lines))
        if getattr(self, "_loaded_id", None) != r["id"]:
            self.saved_lbl.setText("")
        self._loaded_state, self._loaded_id = self._field_state(), r["id"]

    def task_toggled(self, it):
        self.ctx.db.x("UPDATE tasks SET done=? WHERE id=?", (1 if it.checkState() == Qt.Checked else 0, it.data(Qt.UserRole)))
        self.ctx.data_changed.emit()

    def clear_dup(self):
        if self.current:
            self.ctx.db.x("UPDATE institutions SET dup_review='cleared', updated_at=? WHERE id=?", (now_iso(), self.current))
            self.ctx.db.event(self.current, "dup", "Tekrar incelemesi kullanıcı tarafından kapatıldı")
            self.ctx.data_changed.emit()

    def _amount(self, text: str):
        t = text.strip().replace(" ", "")
        if not t:
            return None
        if "," in t and "." in t:
            t = t.replace(".", "").replace(",", ".")
        elif "," in t:
            t = t.replace(",", ".")
        v = float(t)
        return v if v > 0 else None

    def save(self) -> bool:
        if not self.current:
            warn(self, "Kaydetmek için tablodan tek bir firma seçili olmalı.")
            return False
        db = self.ctx.db
        r = db.one("SELECT * FROM institutions WHERE id=?", (self.current,))
        try:
            pledge, recv = self._amount(self.f_pledge.text()), self._amount(self.f_recv.text())
        except ValueError:
            warn(self, "Kaydedilmedi: tutar sayı olmalı (ör. 15000 veya 1.500,50).")
            return False
        follow, dead = parse_user_date(self.f_follow.text()), parse_user_date(self.f_deadline.text())
        if (self.f_follow.text().strip() and not follow) or (self.f_deadline.text().strip() and not dead):
            warn(self, "Kaydedilmedi: tarih biçimi GG.AA.YYYY olmalı.")
            return False
        if pledge and not self.f_pcur.currentData() or recv and not self.f_rcur.currentData():
            warn(self, "Kaydedilmedi: tutar girildiyse para birimini de seçin (TL/EUR/USD birbirine karıştırılmaz).")
            return False
        email = self.f_email.text().strip()
        st, w = im.validate_email(email)
        if st == "suspicious":
            w = (im.ADDRESS_CONFIRMED + ": " + w) if confirm(
                self, f"{email}\n{w}.\n\nAdres bu haliyle DOĞRU mu? (Hayır derseniz gönderim engelli kalır; adresi düzeltip yeniden kaydedin.)") else w
        status = self.f_status.currentData()
        if status == "support_confirmed" and r["app_status"] != "support_confirmed" and not confirm(
                self, "Bu firmayı 'Sponsor oldu' olarak işaretliyorsun.\nFirmadan açık ve kesin bir destek taahhüdü aldın mı?"):
            return False
        assignee = self.f_assignee.text().strip()
        me = get_profile(db).get("full_name", "")
        if assignee != (r["assignee"] or "") and r["assignee"] and not im.assignee_matches(r["assignee"], me) and not confirm(
                self, f"Bu firma '{r['assignee']}' kişisine atanmış. Sorumluyu değiştirmeden önce koordinatörle "
                      "konuştun mu? (Aynı firmaya iki kişi yazmasın.)"):
            return False
        with db.tx():
            db.x("UPDATE institutions SET contact_name=?, email=?, email_norm=?, email_warning=?, language=?, followup_at=?, "
                 "deadline_at=?, pledge_amount=?, pledge_currency=?, pledge_frequency=?, received_amount=?, "
                 "received_currency=?, note=?, assignee=?, request_text=?, updated_at=? WHERE id=?",
                 (self.f_contact.text().strip(), email, im.normalize_email(email), w if st != "ok" else "",
                  self.f_lang.currentData(), follow, dead, pledge, self.f_pcur.currentData() if pledge else None,
                  self.f_pfreq.currentData() if pledge else None, recv, self.f_rcur.currentData() if recv else None,
                  self.f_note.toPlainText().strip(), assignee, self.f_request.toPlainText().strip(), now_iso(),
                  self.current))
            if status != r["app_status"]:
                im.set_app_status(db, self.current, status, "elle değiştirildi")
            im.refresh_duplicates(db)
        saved = db.one("SELECT note, request_text, name FROM institutions WHERE id=?", (self.current,))
        if (saved["note"] or "") != self.f_note.toPlainText().strip() or \
                (saved["request_text"] or "") != self.f_request.toPlainText().strip():
            warn(self, "Kayıt doğrulanamadı: veritabanındaki değer yazdığınla aynı değil. Lütfen tekrar dene.")
            return False
        from ..timeutil import display as _disp
        self._loaded_state = None             # yeniden yüklemeye izin ver; yükleme yeni durumu kaydeder
        self.saved_lbl.setText(f"✓ Kaydedildi ({_disp(now_iso())[-5:]})")
        self.saved_lbl.setStyleSheet("")
        self.ctx.status.emit(f"Kaydedildi: {saved['name'] or ''}")
        self.ctx.data_changed.emit()
        return True

    # --- eylemler ---
    def import_list(self, status_mode: bool):
        f, _ = QFileDialog.getOpenFileName(self, "Sponsor listesini seç", self._start_dir(), "Tablolar (*.xlsx *.csv)")
        if not f:
            return
        self._remember_dir(f)
        dlg = ImportDialog(self.ctx, Path(f), status_mode, self)
        if dlg.exec() != QDialog.Accepted:
            return
        mapping, sheet, camp = dlg.mapping(), dlg.sheet.currentText() or None, dlg.campaign.text().strip()
        who = dlg.only_assignee()
        if "email" not in mapping and "name" not in mapping:
            return warn(self, "En azından Firma veya E-posta kolonu eşlenmeli.")
        paths = self.ctx.paths

        def job(db):
            return im.import_institutions(db, paths, Path(f), mapping, sheet, camp, update_existing=status_mode,
                                          only_assignee=who)

        def done(rep):
            tracking.relink_all(self.ctx.db)
            show_text(self, "İçe aktarma sonucu", rep.summary() + "\n\n" + "\n".join(rep.messages))
        self.ctx.run(job, done, busy="Liste içe aktarılıyor…")

    def import_history(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Eski mailler (.mbox veya .eml)", self._start_dir(),
                                                "Posta dosyaları (*.mbox *.eml)")
        if not files:
            return
        accounts = get_profile(self.ctx.db).get("history_accounts", []) or [self.ctx.account().get("email", "")]
        d = QDialog(self)
        d.setWindowTitle("Geçmiş hangi hesaba ait?")
        v = QVBoxLayout(d)
        v.addWidget(QLabel("Bu dosyalardaki iletilerin ait olduğu posta hesabı (gönderilmiş iletileri ayırt etmek için):"))
        acc = QComboBox()
        acc.setEditable(True)
        acc.addItems(accounts)
        v.addWidget(acc)
        v.addWidget(QLabel("Gönderilmiş iletilerin tamamı (mükerrer başvuru denetimi için) kaydedilir.\n"
                           "Gelen iletilerden yalnız başvurularla eşleşenler kaydedilir; diğerleri atlanır."))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        v.addWidget(bb)
        if d.exec() != QDialog.Accepted:
            return
        account = im.normalize_email(acc.currentText())
        paths = self.ctx.paths

        def job(db):
            out = []
            emls = [Path(x) for x in files if x.lower().endswith(".eml")]
            for x in files:
                if x.lower().endswith(".mbox"):
                    out.append(f"{Path(x).name}: " + tracking.import_mbox(db, paths, Path(x), account).summary())
            if emls:
                out.append(f"{len(emls)} .eml: " + tracking.import_eml_files(db, paths, emls, account).summary())
            return "\n".join(out)
        self.ctx.run(job, lambda s: show_text(self, "Geçmiş aktarımı", s), busy="Geçmiş içe aktarılıyor…")

    def from_history(self):
        if confirm(self, "Eski maillerde yazdığın ama listede bulunmayan her adres için 'Yanıt bekleniyor' durumunda, "
                         "firma adı boş bir kayıt açılacak. Devam edilsin mi?"):
            n = tracking.create_institutions_from_history(self.ctx.db, get_profile(self.ctx.db).get("campaign", ""))
            info(self, f"{n} kayıt oluşturuldu.")
            self.ctx.data_changed.emit()

    def _start_dir(self) -> str:
        d = self.ctx.db.get("last_dir", "")
        return d if d and Path(d).is_dir() else str(Path.home())

    def _remember_dir(self, f: str):
        self.ctx.db.set("last_dir", str(Path(f).parent))

    def export(self):
        from ..timeutil import now_utc
        name = (get_profile(self.ctx.db).get("full_name") or "durum").replace(" ", "_")
        default = Path(self._start_dir()) / f"sponsor_durum_{name}_{now_utc().strftime('%Y%m%d')}.xlsx"
        f, _ = QFileDialog.getSaveFileName(self, "Durumu dışa aktar", str(default),
                                           "Excel (*.xlsx);;CSV (*.csv);;JSON (*.json)")
        if f:
            self._remember_dir(f)
            try:
                im.export_status(self.ctx.db, Path(f))
            except OSError as e:
                return warn(self, f"Yazılamadı: {e}")
            info(self, f"Yazıldı: {f}\n\nBu dosyayı koordinatöre gönderebilirsin; kolon adları ortak listeyle aynıdır.")

    def make_drafts(self, kind: str):
        ids = selected_ids(self.table)
        if not ids:
            return warn(self, "Önce tablodan firma seçin.")
        db = self.ctx.db
        made, skipped = 0, []
        tpl = self.tpl.currentData()
        if tpl and db.one("SELECT kind FROM templates WHERE id=?", (tpl,))["kind"] != kind:
            tpl = None
        for iid in ids:
            r = db.one("SELECT * FROM institutions WHERE id=?", (iid,))
            reason = im.sendable_reason(db, r, kind)
            label = r["name"] or r["email"]
            if reason:
                skipped.append(f"{label}: {reason}")
                continue
            if db.one("SELECT 1 FROM drafts WHERE institution_id=? AND kind=? AND send_status IN "
                      "('draft','needs_review','approved','queued','sending')", (iid, kind)):
                skipped.append(f"{label}: bu türde açık bir taslak zaten var")
                continue
            reply_to, prev = None, ""
            if kind == "reminder":
                last = db.one("SELECT message_id, subject FROM messages WHERE institution_id=? AND direction='out' "
                              "ORDER BY COALESCE(date_utc, created_at) DESC LIMIT 1", (iid,))
                if not last:
                    skipped.append(f"{label}: daha önce gönderilmiş ileti kaydı yok")
                    continue
                reply_to, prev = last["message_id"] or None, last["subject"]
            compose.create_draft(db, iid, kind=kind, template_id=tpl, reply_to_message_id=reply_to, prev_subject=prev)
            made += 1
        self.ctx.data_changed.emit()
        msg = f"{made} taslak hazırlandı. Taslaklar ekranında önizleyip onaylayın."
        if skipped:
            msg += f"\n\n{len(skipped)} firma atlandı:\n" + "\n".join(skipped)
        show_text(self, "Taslak hazırlama", msg)
        if made:
            self.main.goto("drafts")
