"""Ayarlar: posta bağlantısı sihirbazı/testleri, yerel AI, profil, şablonlar, tavanlar, yedek."""
from __future__ import annotations

import os
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea,
                               QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from .. import ai, compose, imap, institutions as im, pop3, providers, service
from ..db import DEFAULT_LIMITS, get_limits, get_profile
from ..team import APP_NAME, DEFAULT_TEAM, EKIPLER, get_team
from ..smtp import SendError, SmtpConfig, SmtpTransport, TLS_MODES, diagnose_smtp
from ..timeutil import display, now_iso, now_utc
from .common import Ctx, confirm, human_size, info, show_text, warn

ICON = {"ok": "✅", "fail": "❌", "skip": "⏭", "warn": "⚠"}

OLLAMA_HELP = """Yerel AI isteğe bağlıdır ve varsayılan olarak kapalıdır; uygulama şablonlarla eksiksiz çalışır.

Bu bilgisayarda Ollama (https://ollama.com) çalışıyorsa "Modelleri listele"ye basıp birini seçin.
Uygulama Ollama kurulumunuzu değiştirmez, model indirmez ve varsayılan olarak yalnız 127.0.0.1'e bağlanır.
"""


class SettingsPage(QWidget):
    def __init__(self, ctx: Ctx, main):
        super().__init__()
        self.ctx, self.main, self._loaded = ctx, main, False
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.ai_enabled = bool(os.environ.get("SPONSORMAIL_AI") or (ctx.db.get("ai", {}) or {}).get("model"))
        tabs = [("Posta hesabı", self._mail_tab), ("Ben", self._profile_tab), ("Takım", self._team_tab),
                ("Şablonlar", self._tpl_tab), ("Gönderim hızı ve eşitleme", self._limits_tab),
                ("Yedek ve veri klasörü", self._backup_tab)]
        if self.ai_enabled:
            tabs.insert(3, ("Yerel AI", self._ai_tab))
        for name, builder in tabs:
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setWidget(builder())
            self.tabs.addTab(sc, name)
        lay.addWidget(self.tabs)

    def refresh(self):
        if not self._loaded:
            self._loaded = True
            self.load_all()
        self._health()
        self._backups()

    # ================================================================ posta
    def _mail_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        if self.ctx.demo:
            v.addWidget(QLabel("<b>DEMO modu:</b> gönderimler sahte yapılır, gerçek sunucuya bağlanılmaz."))
        g0 = QGroupBox("E-posta sağlayıcın")
        f0 = QFormLayout(g0)
        self.m_prov = QComboBox()
        for k, p in providers.PROVIDERS.items():
            self.m_prov.addItem(p["label"], k)
        self.m_prov.activated.connect(self._provider_chosen)
        f0.addRow("Sağlayıcı:", self.m_prov)
        self.m_help = QLabel()
        self.m_help.setWordWrap(True)
        self.m_help.setOpenExternalLinks(True)
        self.m_help.setTextFormat(Qt.RichText)
        self.m_help.setStyleSheet("background:#eef4ff;color:#1b2b45;padding:8px;border-radius:4px;")
        f0.addRow(self.m_help)
        v.addWidget(g0)
        g1 = QGroupBox("1 · Hesap ve giden posta (SMTP)")
        f = QFormLayout(g1)
        self.m_email = QLineEdit()
        self.m_email.setPlaceholderText("mailleri göndereceğin adres")
        self.m_email.editingFinished.connect(self._email_edited)
        self.m_user = QLineEdit()
        self.m_user.setPlaceholderText("boşsa e-posta adresi kullanılır")
        self.m_host = QLineEdit()
        self.m_port = QSpinBox()
        self.m_port.setRange(1, 65535)
        self.m_tls = QComboBox()
        for k, s_ in TLS_MODES.items():
            self.m_tls.addItem(s_, k)
        self.m_pw = QLineEdit()
        self.m_pw.setEchoMode(QLineEdit.Password)
        self.m_pw.setPlaceholderText("yalnız bu oturumun belleğinde tutulur; kaydedilmez")
        f.addRow("E-posta adresi:", self.m_email)
        f.addRow("Şifre:", self.m_pw)
        f.addRow("Kullanıcı adı:", self.m_user)
        f.addRow("SMTP sunucusu:", self.m_host)
        f.addRow("Port:", self.m_port)
        f.addRow("TLS modu:", self.m_tls)
        b = QPushButton("Kaydet ve bağlantıyı sına (mail göndermez)")
        b.clicked.connect(self.test_smtp)
        f.addRow(b)
        self.smtp_res = QLabel("Henüz sınanmadı.")
        self.smtp_res.setWordWrap(True)
        self.smtp_res.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f.addRow(self.smtp_res)
        v.addWidget(g1)

        g2 = QGroupBox("2 · Gelen posta (firmaların yanıtlarını otomatik görmek için)")
        f2 = QFormLayout(g2)
        note = QLabel("Yanıtlar salt okunur alınır; sunucudan hiçbir ileti silinmez veya değiştirilmez. Bu adım "
                      "çalışmazsa da mail gönderebilirsin; yanıtları <i>Gelen yanıtlar → Yanıt içe aktar</i> ile "
                      ".eml dosyası olarak ekleyebilirsin.")
        note.setWordWrap(True)
        f2.addRow(note)
        self.i_proto = QComboBox()
        self.i_proto.addItem("POP3 — TLS, salt okunur (995)", "pop3")
        self.i_proto.addItem("IMAP — TLS, salt okunur (993)", "imap")
        self.i_proto.currentIndexChanged.connect(self._proto_changed)
        f2.addRow("Protokol:", self.i_proto)
        self.i_host = QLineEdit()
        self.i_port = QSpinBox()
        self.i_port.setRange(1, 65535)
        self.i_tls = QComboBox()
        self.i_tls.addItem("SSL/TLS (993)", "ssl")
        self.i_tls.addItem("STARTTLS (143)", "starttls")
        self.i_sent = QCheckBox("Gönderilen mailin kopyasını IMAP 'Gönderilmiş' klasörüne ekle (Gmail'de gerekmez)")
        f2.addRow("Gelen posta sunucusu:", self.i_host)
        f2.addRow("Port:", self.i_port)
        f2.addRow("TLS modu:", self.i_tls)
        f2.addRow(self.i_sent)
        b2 = QPushButton("Kaydet ve gelen postayı sına")
        b2.clicked.connect(self.test_imap)
        f2.addRow(b2)
        self.imap_res = QLabel("Henüz sınanmadı.")
        self.imap_res.setWordWrap(True)
        self.imap_res.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f2.addRow(self.imap_res)
        v.addWidget(g2)

        g3 = QGroupBox("3 · Kendine test maili (isteğe bağlı)")
        f3 = QFormLayout(g3)
        self.t_to = QLineEdit()
        self.t_to.setPlaceholderText("kendi adresin")
        f3.addRow("Test alıcısı:", self.t_to)
        b3 = QPushButton("Test maili gönder")
        b3.clicked.connect(self.send_test)
        f3.addRow(b3)
        self.test_res = QLabel("")
        self.test_res.setWordWrap(True)
        f3.addRow(self.test_res)
        v.addWidget(g3)
        self.health = QLabel()
        self.health.setWordWrap(True)
        v.addWidget(self.health)
        v.addStretch()
        return w

    def _show_provider_help(self, key: str):
        p = providers.PROVIDERS.get(key, providers.PROVIDERS["other"])
        self.m_help.setText(p["help"])

    def _fill_servers(self, acc: dict):
        self.m_host.setText(acc.get("smtp_host", ""))
        self.m_port.setValue(int(acc.get("smtp_port", 587)))
        self.m_tls.setCurrentIndex(max(0, self.m_tls.findData(acc.get("smtp_tls", "starttls"))))
        self.i_proto.setCurrentIndex(max(0, self.i_proto.findData(acc.get("incoming", "pop3"))))
        self.i_host.setText(acc.get("imap_host", ""))
        self.i_port.setValue(int(acc.get("imap_port", 995 if acc.get("incoming", "pop3") == "pop3" else 993)))
        self._proto_changed()
        self.i_tls.setCurrentIndex(max(0, self.i_tls.findData(acc.get("imap_tls", "ssl"))))
        self.i_sent.setChecked(bool(acc.get("sent_copy")))

    def _provider_chosen(self, *_):
        key = self.m_prov.currentData()
        self._show_provider_help(key)
        if key != "other":
            self._fill_servers(providers.apply({}, key))

    def _email_edited(self):
        key = providers.detect(self.m_email.text())
        if key != "other" and key != self.m_prov.currentData():
            self.m_prov.setCurrentIndex(self.m_prov.findData(key))
            self._provider_chosen()

    def _proto_changed(self):
        pop = self.i_proto.currentData() == "pop3"
        self.i_tls.setEnabled(not pop)
        self.i_sent.setEnabled(not pop)
        if pop:
            self.i_sent.setChecked(False)
        if self.i_port.value() in (993, 995, 143):
            self.i_port.setValue(995 if pop else 993)

    def _save_account(self) -> dict:
        old = self.ctx.account()
        acc = {"email": self.m_email.text().strip(), "username": self.m_user.text().strip(),
               "smtp_host": self.m_host.text().strip(), "smtp_port": self.m_port.value(), "smtp_tls": self.m_tls.currentData(),
               "imap_host": self.i_host.text().strip(), "imap_port": self.i_port.value(), "imap_tls": self.i_tls.currentData(),
               "sent_copy": self.i_sent.isChecked(), "incoming": self.i_proto.currentData(),
               "provider": self.m_prov.currentData()}
        db = self.ctx.db
        with db.tx():
            if any(old.get(k) != acc[k] for k in ("email", "username", "imap_host", "imap_port", "imap_tls", "incoming")):
                db.set("imap_verified", False)          # ayar değişti: yeniden doğrulanmalı
            if any(old.get(k) != acc[k] for k in ("email", "username", "smtp_host", "smtp_port", "smtp_tls")):
                db.set("smtp_verified", "")
            db.set("account", acc)
        if self.m_pw.text():
            self.main.set_password(self.m_pw.text())
        return acc

    @staticmethod
    def _fmt(steps) -> str:
        return "<br>".join(f"{ICON[s.status]} <b>{s.name}:</b> {s.detail}" for s in steps)

    def test_smtp(self):
        if self.ctx.demo:
            return warn(self, "Demo modunda gerçek sunucu sınanmaz.")
        acc = self._save_account()
        if not acc["smtp_host"]:
            return warn(self, "SMTP sunucusunu girin.")
        cfg, pw = SmtpConfig.from_account(acc), self.ctx.password
        self.smtp_res.setText("Sınanıyor…")

        def job(db):
            steps = diagnose_smtp(cfg, pw)
            full = all(s.status == "ok" for s in steps)
            db.set("smtp_verified", now_iso() if full else "")
            db.set("smtp_last_test", {"at": now_iso(), "ok": full, "steps": [[s.name, s.status, s.detail] for s in steps]})
            return steps
        self.ctx.run(job, lambda steps: self.smtp_res.setText(
            self._fmt(steps) + ("" if pw else "<br><i>Kimlik doğrulamayı da sınamak için şifreyi girip yeniden deneyin.</i>")),
            on_error=lambda e: self.smtp_res.setText("❌ " + e), busy="SMTP sınanıyor…")

    def test_imap(self):
        if self.ctx.demo:
            return warn(self, "Demo modunda gerçek sunucu sınanmaz.")
        acc = self._save_account()
        is_pop = acc["incoming"] == "pop3"
        cfg, pw = (pop3.Pop3Config if is_pop else imap.ImapConfig).from_account(acc), self.ctx.password
        self.imap_res.setText("Sınanıyor…")

        def job(db):
            steps = pop3.diagnose_pop3(cfg, pw) if is_pop else imap.diagnose_imap(cfg, pw)
            db.set("imap_verified", all(s.status == "ok" for s in steps))
            return steps

        def done(steps):
            ok = all(s.status == "ok" for s in steps)
            tail = ("<br><b>Gelen posta hazır.</b> Yanıtlar uygulama açıkken eşitlenecek." if ok else
                    "<br><b>Gelen posta hazır DEĞİL.</b> Mail göndermeye yine de devam edebilirsin; yanıtları "
                    "Gelen yanıtlar ekranından .eml dosyası olarak içe aktarabilirsin.")
            self.imap_res.setText(self._fmt(steps) + tail)
            if ok:
                self.main.sync_now()
        self.ctx.run(job, done, on_error=lambda e: self.imap_res.setText("❌ " + e), busy="Gelen posta sınanıyor…")

    def send_test(self):
        if self.ctx.demo:
            return warn(self, "Demo modunda gerçek ileti gönderilmez.")
        acc = self._save_account()
        to = self.t_to.text().strip()
        st, w = im.validate_email(to)
        if st != "ok":
            return warn(self, "Test alıcısı: " + w)
        if not acc["email"] or not self.ctx.password:
            return warn(self, "E-posta adresi ve şifre gerekli.")
        if not confirm(self, f"{acc['email']} hesabından {to} adresine TEK bir test maili gönderilecek. Onaylıyor musunuz?"):
            return
        cfg, pw = SmtpConfig.from_account(acc), self.ctx.password
        name = get_profile(self.ctx.db)["full_name"]

        def job(db):
            m = EmailMessage()
            m["From"], m["To"] = formataddr((name, acc["email"])), to
            m["Subject"] = f"{APP_NAME} test iletisi"
            m["Date"] = format_datetime(now_utc())
            m["Message-ID"] = make_msgid(domain=acc["email"].split("@")[-1])
            m.set_content(f"Bu, {APP_NAME} bağlantı testidir. Türkçe karakterler: ığüşöç İĞÜŞÖÇ.\n")
            t = SmtpTransport(cfg, pw)
            try:
                t.open()
                code, resp = t.send(acc["email"], to, m.as_bytes(), lambda: None)
                return f"✅ Sunucu kabul etti: {code} {resp}. (Teslim edildiğini gelen kutunuzdan doğrulayın.)"
            except SendError as e:
                return f"❌ {e.cls}: {e.message}"
            finally:
                t.close()
        self.ctx.run(job, self.test_res.setText, on_error=lambda e: self.test_res.setText("❌ " + e), busy="Test maili gönderiliyor…")

    def _health(self):
        db = self.ctx.db
        last = db.get("smtp_last_test")
        self.health.setText(
            f"<b>Bağlantı sağlığı</b> — SMTP: {'tam doğrulandı ' + display(db.get('smtp_verified')) if db.get('smtp_verified') else ('son test ' + display(last['at']) + ' (eksik/başarısız)' if last else 'sınanmadı')}"
            f" · Gelen posta ({(self.ctx.account().get('incoming') or 'pop3').upper()}): {'doğrulandı' if db.get('imap_verified') else 'doğrulanmadı'}"
            f" · Oturum şifresi: {'bellekte' if self.ctx.password else 'girilmedi'}")

    # ================================================================ AI
    def _ai_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        f = QFormLayout()
        self.a_url = QLineEdit()
        self.a_remote = QCheckBox("Loopback dışı adrese izin ver (önerilmez: posta içeriği o makineye gider)")
        self.a_model = QComboBox()
        self.a_model.setMinimumWidth(360)
        b = QPushButton("Modelleri listele")
        b.clicked.connect(self.list_models)
        h = QHBoxLayout()
        h.addWidget(self.a_model, 1)
        h.addWidget(b)
        f.addRow("Ollama adresi:", self.a_url)
        f.addRow("", self.a_remote)
        f.addRow("Model:", h)
        v.addLayout(f)
        s = QPushButton("AI ayarını kaydet")
        s.clicked.connect(self.save_ai)
        v.addWidget(s)
        self.a_status = QLabel()
        self.a_status.setWordWrap(True)
        v.addWidget(self.a_status)
        info_ = QLabel("AI yalnız taslak metni ve sınıflandırma ÖNERİSİ üretir. İleti gönderemez, alıcı veya ek seçemez, komut "
                       "çalıştıramaz; önerileri başvuru durumunu kendiliğinden değiştirmez. Ücretli/bulut API kullanılmaz.")
        info_.setWordWrap(True)
        v.addWidget(info_)
        t = QPlainTextEdit(OLLAMA_HELP)
        t.setReadOnly(True)
        v.addWidget(t, 1)
        return w

    def list_models(self):
        url, remote = self.a_url.text().strip() or ai.DEFAULT_URL, self.a_remote.isChecked()
        wanted = (self.ctx.db.get("ai", {}) or {}).get("model")

        def done(models):
            self.a_model.clear()
            self.a_model.addItem("— AI kullanma (yalnız şablon) —", "")
            for m in models:
                self.a_model.addItem(f"{m['name']}   ({human_size(m['size'])}{', ' + m['params'] if m['params'] else ''})", m["name"])
            if wanted:
                self.a_model.setCurrentIndex(max(0, self.a_model.findData(wanted)))
            self.a_status.setText(f"✅ Ollama yanıt verdi: {len(models)} model bulundu. Birini seçip kaydedin."
                                  if models else "Ollama çalışıyor ama kurulu model yok.")
        self.ctx.run(lambda db: ai.list_models(url, remote), done,
                     on_error=lambda e: self.a_status.setText(f"❌ {e}<br>AI olmadan şablonlarla devam edebilirsiniz."),
                     busy="Ollama sorgulanıyor…")

    def save_ai(self):
        url = self.a_url.text().strip() or ai.DEFAULT_URL
        if not self.a_remote.isChecked() and not ai.is_loopback(url):
            return warn(self, "Adres loopback değil. Yalnız 127.0.0.1/localhost'a izin verilir (ya da kutuyu bilerek işaretleyin).")
        self.ctx.db.set("ai", {"url": url, "model": self.a_model.currentData() or "", "allow_remote": self.a_remote.isChecked()})
        self.a_status.setText("Kaydedildi: " + (self.a_model.currentData() or "AI kapalı (şablon modu)"))
        self.ctx.data_changed.emit()

    # ================================================================ ben (profil)
    def _profile_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        intro = QLabel("Maillerin imzasında ve gönderen adında bu bilgiler kullanılır. <b>Adın</b>, ortak sponsor "
                       "listesindeki Sorumlu / Görevli ekip üyesi kolonunda nasıl yazıyorsa öyle olmalı.")
        intro.setWordWrap(True)
        f.addRow(intro)
        self.p_name = QLineEdit()
        self.p_ekip = QComboBox()
        for k, e in EKIPLER.items():
            self.p_ekip.addItem(e[0], k)
        self.p_role = QLineEdit()
        self.p_role.setPlaceholderText("boşsa: '<Ekip> Ekibi Üyesi' — ör. 'Mekanik Ekip Lideri'")
        f.addRow("Adın soyadın:", self.p_name)
        f.addRow("Ekibin:", self.p_ekip)
        f.addRow("İmzadaki unvanın:", self.p_role)
        self.p_phone = QLineEdit()
        self.p_inc = QCheckBox("Telefonumu imzaya ekle (varsayılan: kapalı)")
        f.addRow("Telefon:", self.p_phone)
        f.addRow("", self.p_inc)
        self.p_hist = QLineEdit()
        f.addRow("Eski yazışmaların hesap(lar)ı:", self.p_hist)
        h = QLabel("<small>Virgülle ayır. Bu hesaplardan içe aktarılan eski mailler, aynı firmaya ikinci kez "
                   "yazmayı önlemek için kullanılır. Çoğu kişi için boş kalabilir.</small>")
        h.setWordWrap(True)
        f.addRow(h)
        b = QPushButton("Kaydet")
        b.clicked.connect(self.save_profile)
        f.addRow(b)
        return w

    def save_profile(self):
        name = self.p_name.text().strip()
        if len(name.split()) < 2:
            return warn(self, "Adını ve soyadını yaz.")
        prof = dict(self.ctx.db.get("profile", {}) or {})
        prof.update({"full_name": name, "ekip": self.p_ekip.currentData(), "role": self.p_role.text().strip(),
                     "phone": self.p_phone.text().strip(), "include_phone": self.p_inc.isChecked(),
                     "history_accounts": [im.normalize_email(x) for x in self.p_hist.text().split(",") if x.strip()]})
        self.ctx.db.set("profile", prof)
        im.refresh_duplicates(self.ctx.db)
        info(self, "Kaydedildi. Mevcut taslaklar değişmez; yeni taslaklar bu bilgilerle hazırlanır.")
        self.ctx.data_changed.emit()

    # ================================================================ takım
    TEAM_FIELDS = [("team_name", "Takım adı"), ("team_name_en", "Takım adı (İngilizce)"), ("university", "Üniversite"),
                   ("university_en", "Üniversite (İngilizce)"), ("project", "Proje / İHA adı"),
                   ("team_email", "Takım e-postası (her mailde CC)"), ("website", "Web sitesi"),
                   ("instagram", "Instagram"), ("competitions", "Yarışmalar"), ("competitions_en", "Yarışmalar (İngilizce)"),
                   ("campaign", "Kampanya adı")]

    def _team_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        intro = QLabel("Takımın ortak bilgileri hazır gelir; <b>değiştirmen gerekmez</b>. Buradaki değişiklik yalnız "
                       "senin bilgisayarındaki uygulamayı etkiler.")
        intro.setWordWrap(True)
        f.addRow(intro)
        self.tm = {}
        for key, label in self.TEAM_FIELDS:
            self.tm[key] = QLineEdit()
            self.tm[key].setPlaceholderText(DEFAULT_TEAM.get(key, ""))
            f.addRow(label + ":", self.tm[key])
        h = QHBoxLayout()
        b = QPushButton("Kaydet")
        b.clicked.connect(self.save_team)
        r = QPushButton("Takımın varsayılanlarına dön")
        r.clicked.connect(self.reset_team)
        h.addWidget(b)
        h.addWidget(r)
        h.addStretch()
        f.addRow(h)
        return w

    def save_team(self):
        vals = {k: e.text().strip() for k, e in self.tm.items()}
        te = vals.get("team_email") or DEFAULT_TEAM["team_email"]
        if im.validate_email(te)[0] != "ok":
            return warn(self, f"Takım e-postası geçersiz görünüyor: {te}")
        self.ctx.db.set("team", {k: v for k, v in vals.items() if v and v != DEFAULT_TEAM.get(k)})
        for did in [r["id"] for r in self.ctx.db.q("SELECT id FROM drafts WHERE send_status='approved'")]:
            compose.revalidate_approval(self.ctx.db, did)
        info(self, "Kaydedildi. Yeni taslaklar bu bilgilerle hazırlanır. (CC adresi değiştiyse onaylı taslakların "
                   "onayı düşer.)")
        self.ctx.data_changed.emit()

    def reset_team(self):
        if confirm(self, "Takım bilgileri uygulamanın varsayılanlarına dönsün mü?"):
            self.ctx.db.set("team", {})
            self._load_team()
            self.ctx.data_changed.emit()

    def _load_team(self):
        t = get_team(self.ctx.db)
        for k, e in self.tm.items():
            e.setText(t.get(k, ""))

    # ================================================================ şablonlar
    def _tpl_tab(self) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        left = QVBoxLayout()
        self.tl = QListWidget()
        self.tl.currentItemChanged.connect(self.tpl_load)
        left.addWidget(self.tl)
        nb = QPushButton("Yeni şablon")
        nb.clicked.connect(self.tpl_new)
        db_ = QPushButton("Sil")
        db_.clicked.connect(self.tpl_delete)
        left.addWidget(nb)
        left.addWidget(db_)
        h.addLayout(left, 1)
        right = QVBoxLayout()
        f = QFormLayout()
        self.t_name = QLineEdit()
        self.t_lang = QComboBox()
        self.t_lang.addItem("Türkçe", "tr")
        self.t_lang.addItem("İngilizce", "en")
        self.t_kind = QComboBox()
        for k, s in (("first", "İlk başvuru"), ("reminder", "Hatırlatma"), ("reply", "Yanıt")):
            self.t_kind.addItem(s, k)
        self.t_subj = QLineEdit()
        f.addRow("Ad:", self.t_name)
        f.addRow("Dil:", self.t_lang)
        f.addRow("Tür:", self.t_kind)
        f.addRow("Konu:", self.t_subj)
        right.addLayout(f)
        self.t_body = QPlainTextEdit()
        right.addWidget(self.t_body, 1)
        ph = QLabel("Yer tutucular: " + compose.PLACEHOLDER_HELP)
        ph.setWordWrap(True)
        ph.setTextInteractionFlags(Qt.TextSelectableByMouse)
        right.addWidget(ph)
        note = QLabel("<small>Takımın hazır şablonları güncellemelerle yenilenir. Hazır bir şablonu düzenleyip "
                      "kaydedersen senin için ayrı bir kopya oluşur ve taslaklarda o kullanılır.</small>")
        note.setWordWrap(True)
        right.addWidget(note)
        sb = QPushButton("Şablonu kaydet")
        sb.clicked.connect(self.tpl_save)
        right.addWidget(sb)
        h.addLayout(right, 3)
        return w

    def tpl_list(self, select=None):
        self.tl.blockSignals(True)
        self.tl.clear()
        for t in self.ctx.db.q("SELECT * FROM templates ORDER BY kind, language, id"):
            it = QListWidgetItem(t["name"])
            it.setData(Qt.UserRole, t["id"])
            self.tl.addItem(it)
            if t["id"] == select:
                self.tl.setCurrentItem(it)
        self.tl.blockSignals(False)
        if self.tl.currentItem() is None and self.tl.count():
            self.tl.setCurrentRow(0)
        self.tpl_load()

    def tpl_load(self, *_):
        it = self.tl.currentItem()
        t = self.ctx.db.one("SELECT * FROM templates WHERE id=?", (it.data(Qt.UserRole),)) if it else None
        if not t:
            return
        self.t_name.setText(t["name"])
        self.t_lang.setCurrentIndex(self.t_lang.findData(t["language"]))
        self.t_kind.setCurrentIndex(self.t_kind.findData(t["kind"]))
        self.t_subj.setText(t["subject"])
        self.t_body.setPlainText(t["body"])

    def tpl_new(self):
        cur = self.ctx.db.x("INSERT INTO templates(name, language, kind, subject, body, builtin, updated_at) VALUES(?,?,?,?,?,0,?)",
                            ("Yeni şablon", "tr", "first", "Konu", "{hitap}\n\n…\n\nSaygılarımla,\n{ad_soyad}", now_iso()))
        self.tpl_list(cur.lastrowid)

    def tpl_save(self):
        it = self.tl.currentItem()
        if not it:
            return
        db = self.ctx.db
        tid = it.data(Qt.UserRole)
        vals = (self.t_name.text().strip() or "Adsız", self.t_lang.currentData(), self.t_kind.currentData(),
                self.t_subj.text().strip(), self.t_body.toPlainText(), now_iso())
        t = db.one("SELECT * FROM templates WHERE id=?", (tid,))
        if t and t["builtin"]:
            if (t["subject"], t["body"], t["language"], t["kind"]) == (vals[3], vals[4], vals[1], vals[2]):
                return info(self, "Değişiklik yok.")
            name = vals[0] if vals[0] != t["name"] else vals[0] + " (benim)"
            tid = db.x("INSERT INTO templates(name, language, kind, subject, body, builtin, updated_at) "
                       "VALUES(?,?,?,?,?,0,?)", (name, *vals[1:])).lastrowid
            info(self, f"Kendi kopyan '{name}' olarak kaydedildi; bu türdeki yeni taslaklarda o kullanılacak.")
        else:
            db.x("UPDATE templates SET name=?, language=?, kind=?, subject=?, body=?, updated_at=? WHERE id=?",
                 (*vals, tid))
        self.tpl_list(tid)
        self.ctx.data_changed.emit()

    def tpl_delete(self):
        it = self.tl.currentItem()
        if not it:
            return
        if self.ctx.db.one("SELECT builtin FROM templates WHERE id=?", (it.data(Qt.UserRole),))["builtin"]:
            return warn(self, "Takımın hazır şablonları silinemez; yalnız kendi kopyalarını silebilirsin.")
        if confirm(self, "Şablon silinsin mi?"):
            self.ctx.db.x("DELETE FROM templates WHERE id=?", (it.data(Qt.UserRole),))
            self.tpl_list()

    # ================================================================ tavanlar
    def _limits_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        lbl = QLabel("Mailler arka arkaya değil, aralıklı gönderilir; bu, spam'e düşme ve hesabın geçici olarak "
                     "engellenme riskini azaltır. Bunlar ihtiyatlı <b>yerel</b> sınırlardır, sağlayıcının resmî limiti "
                     "değildir. Sunucu bir sınır yanıtı verirse kuyruk durur ve sunucunun istediği kadar beklenir.")
        lbl.setWordWrap(True)
        f.addRow(lbl)
        self.l_int, self.l_hour, self.l_day, self.l_att, self.l_sync, self.l_days = (QSpinBox() for _ in range(6))
        self.l_int.setRange(5, 3600)
        self.l_hour.setRange(1, 500)
        self.l_day.setRange(1, 2000)
        self.l_att.setRange(1, 10)
        self.l_sync.setRange(2, 240)
        self.l_days.setRange(1, 3650)
        f.addRow("İletiler arası bekleme (sn):", self.l_int)
        f.addRow("Saatlik tavan:", self.l_hour)
        f.addRow("Günlük tavan:", self.l_day)
        f.addRow("Geçici hatada en çok deneme:", self.l_att)
        f.addRow("Gelen posta eşitleme aralığı (dk):", self.l_sync)
        f.addRow("İlk eşitlemede geriye bakılacak gün:", self.l_days)
        b = QPushButton("Kaydet")
        b.clicked.connect(self.save_limits)
        f.addRow(b)
        r = QPushButton("Gelen kutusunu baştan tara (mükerrer kayıt oluşturmaz)")
        r.clicked.connect(lambda: self.main.sync_now(manual=True, full=True))
        f.addRow(r)
        return w

    def save_limits(self):
        self.ctx.db.set("limits", {"interval_sec": self.l_int.value(), "per_hour": self.l_hour.value(),
                                   "per_day": self.l_day.value(), "max_attempts": self.l_att.value()})
        self.ctx.db.set("sync", {"minutes": self.l_sync.value(), "first_days": self.l_days.value()})
        self.main.apply_sync_interval()
        self.ctx.data_changed.emit()
        info(self, "Kaydedildi.")

    # ================================================================ yedek
    def _backup_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        lb = QLabel(f"Tüm veriler (veritabanı, ekler, mail arşivi, loglar) şu klasörde durur:<br><code>{self.ctx.paths.data}</code>"
                    "<br>Uygulamayı yeniden kurmak/güncellemek bu klasöre dokunmaz. Yedek; veritabanını, ekleri ve mail "
                    "arşivlerini bu klasördeki <code>yedekler</code> altına tek zip olarak yazar. Şifre hiçbir yerde "
                    "saklanmadığı için yedekte de bulunmaz.")
        lb.setWordWrap(True)
        lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(lb)
        h = QHBoxLayout()
        o = QPushButton("Veri klasörünü aç")
        o.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.ctx.paths.data))))
        b = QPushButton("Şimdi yedek al")
        b.clicked.connect(self.backup)
        h.addWidget(o)
        h.addWidget(b)
        h.addStretch()
        v.addLayout(h)
        self.bl = QListWidget()
        v.addWidget(self.bl, 1)
        rh = QHBoxLayout()
        vb = QPushButton("Seçili yedeği doğrula")
        vb.clicked.connect(self.verify_selected)
        r = QPushButton("Seçili yedeği geri yükle…")
        r.setToolTip("Önce yedek doğrulanır ve neyin değişeceği gösterilir; onay verirsen mevcut durum yedeklenir.")
        r.clicked.connect(lambda: self.restore())
        rf = QPushButton("Başka bir yedek dosyasından geri yükle…")
        rf.clicked.connect(self.restore_from_file)
        for x in (vb, r, rf):
            rh.addWidget(x)
        rh.addStretch()
        v.addLayout(rh)
        e = QPushButton("Durum tablosunu dışa aktar (Excel / CSV / JSON)…")
        e.clicked.connect(lambda: self.main.pages["institutions"].export())
        v.addWidget(e)
        return w

    def _backups(self):
        self.bl.clear()
        for f in sorted(self.ctx.paths.backups.glob("yedek_*.zip"), reverse=True):
            try:
                size = human_size(f.stat().st_size)
            except OSError:
                continue
            it = QListWidgetItem(f"{f.name}   ({size})")
            it.setData(Qt.UserRole, str(f))
            self.bl.addItem(it)

    def backup(self):
        paths = self.ctx.paths

        def done(p):
            self._backups()
            info(self, f"Yedek alındı ve doğrulandı:\n{p}")
        self.ctx.run(lambda db: service.create_backup(paths), done,
                     on_error=lambda e: warn(self, f"Yedek alınamadı; mevcut veriler etkilenmedi.\n\n{e}"),
                     busy="Yedek alınıyor…")

    def _selected_backup(self):
        it = self.bl.currentItem()
        if not it:
            warn(self, "Listeden bir yedek seç.")
            return None
        return Path(it.data(Qt.UserRole))

    def verify_selected(self):
        p = self._selected_backup()
        if p:
            self.ctx.run(lambda db: service.verify_backup(p),
                         lambda i: info(self, f"✓ {p.name} sağlam.\n\n" + self._describe(i)),
                         on_error=lambda e: warn(self, f"✗ {p.name} doğrulanamadı:\n\n{e}"), busy="Yedek doğrulanıyor…")

    @staticmethod
    def _describe(i) -> str:
        return (f"Oluşturulma: {display(i.created_at) if i.created_at else 'bilinmiyor (eski biçim)'}"
                f"{(' · uygulama ' + i.app_version) if i.app_version else ''} · şema v{i.schema_version}\n"
                f"İçerik: {', '.join(f'{v} {k}' for k, v in i.counts.items())}; {i.files} dosya, "
                f"{human_size(i.total_bytes)}\n"
                f"Doğrulama: ZIP yapısı ve CRC ✓ · veritabanı bütünlüğü ✓ · "
                f"{'her dosyanın SHA-256 değeri ✓' if i.has_manifest else 'SHA-256 listesi yok (v1.0.0 biçimi)'}")

    def restore_from_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Yedek dosyası seç", str(Path.home()), "Yedek (*.zip)")
        if f:
            self.restore(Path(f))

    def restore(self, path: Path | None = None):
        path = path or self._selected_backup()
        if not path:
            return
        if self.main.pages["queue"].running():
            return warn(self, "Önce gönderim kuyruğunu duraklat.")
        for key in self.main.unsaved_pages():
            if not self.main.pages[key].confirm_leave():
                return
        paths = self.ctx.paths
        self.ctx.run(lambda db: (service.verify_backup(path), service.current_counts(paths)),
                     lambda res: self._confirm_restore(path, *res),
                     on_error=lambda e: warn(self, f"Bu yedek geri yüklenemez; hiçbir şey değiştirilmedi.\n\n{e}"),
                     busy="Yedek doğrulanıyor…")

    def _confirm_restore(self, path: Path, i, now: dict):
        mode = "demo" if self.ctx.demo else "real"
        if i.mode and i.mode != mode:
            return warn(self, f"Bu yedek {'demo' if i.mode == 'demo' else 'gerçek'} veriye ait; buraya geri yüklenemez.")
        rows = "\n".join(f"  {k:<14} şu an {now.get(k, 0):>6}   →   yedekte {v:>6}" for k, v in i.counts.items())
        text = (f"Geri yüklenecek yedek: {path.name}\n{self._describe(i)}\n\n"
                f"NE DEĞİŞECEK — mevcut veriler yedektekilerle DEĞİŞTİRİLECEK:\n{rows}\n"
                "  ayrıca: ekler, gönderim/gelen mail arşivleri, içe aktarılan liste kopyaları ve ayarlar "
                "(posta hesabı, profil, takım, şablonlar)\n\n"
                "DEĞİŞMEYECEK: loglar ve diğer yedek dosyaları.\n\n"
                "GÜVENLİK: Değişiklikten önce mevcut durumun tam yedeği alınır. Bir adım başarısız olursa hiçbir şey "
                "değişmez ve mevcut verilerin olduğu gibi kalır. İşlem bitince uygulama kapanır; yeniden açman gerekir.")
        if show_text(self, "Yedekten geri yükle — onay", text, ok_text="Anladım, geri yükle"):
            self.main.restore_and_quit(path)

    # ================================================================ yükleme
    def load_all(self):
        db = self.ctx.db
        acc = self.ctx.account()
        key = acc.get("provider") or providers.detect(acc.get("email", ""))
        if not acc.get("smtp_host"):
            acc = providers.apply(acc, key if key != "other" else "etu")
        self.m_prov.setCurrentIndex(max(0, self.m_prov.findData(key)))
        self._show_provider_help(key)
        self.m_email.setText(acc.get("email", ""))
        self.m_user.setText(acc.get("username", ""))
        self._fill_servers(acc)
        last = db.get("smtp_last_test")
        if last:
            self.smtp_res.setText(f"Son test ({display(last['at'])}):<br>" +
                                  "<br>".join(f"{ICON[s]} <b>{n}:</b> {d}" for n, s, d in last["steps"]))
        if self.ai_enabled:
            a = db.get("ai", {}) or {}
            self.a_url.setText(a.get("url") or ai.DEFAULT_URL)
            self.a_remote.setChecked(bool(a.get("allow_remote")))
            self.a_model.addItem(a.get("model") or "— AI kullanma (yalnız şablon) —", a.get("model") or "")
            self.a_status.setText("Mevcut modelleri görmek için “Modelleri listele”ye basın.")
        p = get_profile(db)
        self.p_name.setText(p.get("full_name", ""))
        self.p_ekip.setCurrentIndex(max(0, self.p_ekip.findData(p.get("ekip", "genel"))))
        self.p_role.setText(p.get("role", ""))
        self.p_phone.setText(p.get("phone", ""))
        self.p_inc.setChecked(bool(p.get("include_phone")))
        self.p_hist.setText(", ".join(p.get("history_accounts", [])))
        self._load_team()
        self.tpl_list()
        lim = get_limits(db)
        self.l_int.setValue(lim["interval_sec"])
        self.l_hour.setValue(lim["per_hour"])
        self.l_day.setValue(lim["per_day"])
        self.l_att.setValue(lim["max_attempts"])
        s = db.get("sync", {}) or {}
        self.l_sync.setValue(int(s.get("minutes", 10)))
        self.l_days.setValue(int(s.get("first_days", 120)))
