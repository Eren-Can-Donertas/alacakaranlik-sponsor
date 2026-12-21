"""Hazır posta sağlayıcı ayarları. Kullanıcı yalnız adresini girer; sunucu/port buradan gelir."""
from __future__ import annotations

PROVIDERS: dict[str, dict] = {
    "etu": {
        "label": "TOBB ETÜ (@etu.edu.tr)",
        "domains": ["etu.edu.tr"],
        "smtp_host": "mail.etu.edu.tr", "smtp_port": 587, "smtp_tls": "starttls",
        "incoming": "pop3", "imap_host": "mail.etu.edu.tr", "imap_port": 995, "imap_tls": "ssl", "sent_copy": False,
        "help": "Şifre, UBS/Webmail şifrenle aynıdır. Giden sunucu mail.etu.edu.tr:587 (TLS); yanıtlar POP3 (995) ile "
                "salt okunur alınır, sunucudan hiçbir ileti silinmez.",
    },
    "gmail": {
        "label": "Gmail",
        "domains": ["gmail.com", "googlemail.com"],
        "smtp_host": "smtp.gmail.com", "smtp_port": 587, "smtp_tls": "starttls",
        "incoming": "imap", "imap_host": "imap.gmail.com", "imap_port": 993, "imap_tls": "ssl", "sent_copy": False,
        "help": "Gmail normal şifrenle girişe izin vermez; <b>uygulama şifresi</b> gerekir (bir kerelik, 2 dakika):<br>"
                "1) Google hesabında 2 adımlı doğrulama açık olmalı.<br>"
                "2) <a href='https://myaccount.google.com/apppasswords'>myaccount.google.com/apppasswords</a> adresine "
                "gir, ad olarak \"Sponsor\" yaz, <b>Oluştur</b>'a bas.<br>"
                "3) Çıkan 16 harfli şifreyi buradaki şifre kutusuna yapıştır (boşluklar önemli değil).<br>"
                "Gmail gönderdiğin mailleri kendisi \"Gönderilmiş\" klasörüne koyar.",
    },
    "outlook": {
        "label": "Outlook / Hotmail",
        "domains": ["outlook.com", "outlook.com.tr", "hotmail.com", "hotmail.com.tr", "live.com", "msn.com"],
        "smtp_host": "smtp-mail.outlook.com", "smtp_port": 587, "smtp_tls": "starttls",
        "incoming": "imap", "imap_host": "outlook.office365.com", "imap_port": 993, "imap_tls": "ssl", "sent_copy": False,
        "help": "Microsoft kişisel hesaplarda şifreyle girişi kısıtlamış olabilir. Bağlantı testi başarısız olursa "
                "ETÜ veya Gmail adresini kullan.",
    },
    "other": {
        "label": "Diğer (sunucuyu elle gir)",
        "domains": [],
        "help": "Sunucu adlarını ve portları e-posta sağlayıcının yardım sayfasından öğrenip aşağıya gir.",
    },
}


def detect(email: str) -> str:
    dom = (email or "").strip().lower().rsplit("@", 1)[-1] if "@" in (email or "") else ""
    for key, p in PROVIDERS.items():
        if dom in p["domains"]:
            return key
    return "other"


def apply(acc: dict, key: str) -> dict:
    """Hesap sözlüğüne sağlayıcının sunucu ayarlarını yazar (adres/kullanıcı adı korunur)."""
    p = PROVIDERS.get(key, {})
    out = dict(acc)
    for k in ("smtp_host", "smtp_port", "smtp_tls", "incoming", "imap_host", "imap_port", "imap_tls", "sent_copy"):
        if k in p:
            out[k] = p[k]
    out["provider"] = key
    return out
