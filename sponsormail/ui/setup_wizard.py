"""İlk açılış: adın, ekibin ve e-posta adresin. Takım bilgileri hazır gelir; sunucu ayarları adresten bulunur."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QVBoxLayout)

from .. import institutions as im, providers
from ..db import get_profile
from ..team import APP_NAME, EKIPLER, get_team
from .common import Ctx, warn


class SetupWizard(QDialog):
    def __init__(self, ctx: Ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        t = get_team(ctx.db)
        p = get_profile(ctx.db)
        acc = ctx.account()
        self.setWindowTitle(f"{APP_NAME} — Hoş geldin")
        self.setMinimumWidth(560)
        v = QVBoxLayout(self)
        head = QLabel(f"<h2>Hoş geldin!</h2>Bu uygulama {t['university']} {t['team_name']} sponsorluk maillerini "
                      f"senin adına hazırlar ve gönderir. Her mailde takım adresi (<b>{t['team_email']}</b>) "
                      "otomatik olarak CC'ye eklenir.<br><br>Sadece üç bilgi gerekiyor:")
        head.setWordWrap(True)
        v.addWidget(head)
        f = QFormLayout()
        self.name = QLineEdit(p.get("full_name", ""))
        self.name.setPlaceholderText("ör. Deniz Yılmaz")
        self.ekip = QComboBox()
        for k, e in EKIPLER.items():
            self.ekip.addItem(e[0], k)
        self.ekip.setCurrentIndex(max(0, self.ekip.findData(p.get("ekip", "genel"))))
        self.email = QLineEdit(acc.get("email", ""))
        self.email.setPlaceholderText("mailleri göndereceğin adres, ör. ad.soyad@etu.edu.tr")
        self.email.textChanged.connect(self._email_changed)
        f.addRow("Adın soyadın:", self.name)
        f.addRow("Ekibin:", self.ekip)
        f.addRow("E-posta adresin:", self.email)
        v.addLayout(f)
        hint = QLabel("<small>Adın, ortak sponsor listesindeki <b>Sorumlu / Görevli ekip üyesi</b> kolonunda nasıl "
                      "yazılıyorsa öyle olsun; uygulama sana atanan firmaları buna göre bulur.</small>")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.prov = QLabel()
        self.prov.setWordWrap(True)
        self.prov.setOpenExternalLinks(True)
        self.prov.setTextFormat(Qt.RichText)
        self.prov.setStyleSheet("background:#eef4ff;color:#1b2b45;padding:8px;border-radius:4px;")
        v.addWidget(self.prov)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Kaydet ve başla")
        bb.button(QDialogButtonBox.Cancel).setText("Sonra")
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self._email_changed()

    def _email_changed(self):
        key = providers.detect(self.email.text())
        p = providers.PROVIDERS[key]
        if not self.email.text().strip():
            self.prov.setText("E-posta adresini yazınca sunucu ayarları otomatik bulunur.")
        else:
            self.prov.setText(f"<b>{p['label']}</b><br>{p['help']}<br><br>Şifren uygulama her açıldığında sorulur ve "
                              "hiçbir yere kaydedilmez.")

    def _save(self):
        name, email = self.name.text().strip(), self.email.text().strip()
        if len(name.split()) < 2:
            return warn(self, "Adını ve soyadını yaz (maillerin imzasında kullanılır).")
        if im.validate_email(email)[0] != "ok":
            return warn(self, "E-posta adresi geçersiz görünüyor.")
        db = self.ctx.db
        prof = dict(db.get("profile", {}) or {})
        prof.update({"full_name": name, "ekip": self.ekip.currentData()})
        old = self.ctx.account()
        acc = dict(old)
        acc.update({"email": email, "username": email})
        if old.get("email") != email or not old.get("smtp_host"):
            acc = providers.apply(acc, providers.detect(email))
        with db.tx():
            db.set("profile", prof)
            if old != acc:
                db.set("smtp_verified", "")
                db.set("imap_verified", False)
            db.set("account", acc)
            db.set("setup_done", True)
        self.accept()


def needs_setup(ctx: Ctx) -> bool:
    return not ctx.demo and (not (get_profile(ctx.db).get("full_name") or "").strip()
                             or not ctx.account().get("email"))
