"""Takımın ortak bilgileri. Uygulama bu değerlerle hazır gelir; Ayarlar > Takım ekranından değiştirilebilir.

Buradaki metinler her üyenin maillerine girer. Değiştirmek için bu dosyayı güncelleyip yeni sürüm yayınlamak
yeterlidir: üyeler kurulum satırını yeniden çalıştırınca yeni değerler gelir (kendi değiştirdikleri alanlar korunur).
"""
from __future__ import annotations

APP_NAME = "Alacakaranlık Sponsor"
APP_ID = "AlacakaranlikSponsor"            # klasör/dosya adlarında kullanılır (ASCII)

DEFAULT_TEAM = {
    "team_name": "Alacakaranlık İHA Takımı",
    "team_name_en": "Alacakaranlık UAV Team",
    "university": "TOBB ETÜ",
    "university_en": "TOBB University of Economics and Technology",
    "project": "ZİFİR",
    "team_email": "alacakaranlik.iha@gmail.com",   # her mailde CC'ye eklenir
    "website": "www.alacakaranlikiha.com",
    "instagram": "instagram.com/alacakaranlik.iha",
    "competitions": "TEKNOFEST Savaşan İHA ve RoboNation SUAS",
    "competitions_en": "TEKNOFEST Fighter UAV and RoboNation SUAS",
    "campaign": "ZİFİR 2027 Sponsorluk",
}

# anahtar: (Türkçe ad, İngilizce ad, varsayılan talep TR, varsayılan talep EN)
EKIPLER = {
    "bilgisayar": ("Bilgisayar ve Yazılım", "Computer and Software",
                   "görev bilgisayarı, kamera, GPU erişimi, yazılım lisansı veya otonomi ve görüntü işleme alanında "
                   "teknik mentorluk desteği",
                   "a mission computer, camera, GPU access, software licences or technical mentoring in autonomy "
                   "and computer vision"),
    "elektrik": ("Elektrik-Elektronik ve Aviyonik", "Electrical-Electronics and Avionics",
                 "PCB üretimi ve dizgisi, elektronik komponent, batarya, telemetri, test ekipmanı veya aviyonik "
                 "mentorluğu",
                 "PCB manufacturing and assembly, electronic components, batteries, telemetry, test equipment "
                 "or avionics mentoring"),
    "mekanik": ("Mekanik", "Mechanical",
                "kompozit malzeme, CNC ve 3B baskı ile üretim, yapısal analiz yazılımı lisansı veya atölye desteği",
                "composite materials, CNC and 3D-printed manufacturing, structural analysis software licences "
                "or workshop support"),
    "genel": ("Genel Sponsorluk", "General Sponsorship",
              "nakdî destek ya da ulaşım, konaklama, yemek veya ürün desteği",
              "financial support or support with travel, accommodation, food or products"),
}


def get_team(db) -> dict:
    t = dict(DEFAULT_TEAM)
    t.update({k: v for k, v in (db.get("team", {}) or {}).items() if v not in (None, "")})
    return t


def ekip_key(text: str | None) -> str:
    """Listedeki 'İlgili ekip' metnini (ör. 'Elektrik / aviyonik', 'Sponsorluk / genel') ekip anahtarına çevirir."""
    from .institutions import fold
    f = fold(text or "")
    if not f:
        return ""
    for key, words in (("bilgisayar", ("bilgisayar", "yazilim", "software", "computer")),
                       ("elektrik", ("elektrik", "elektronik", "aviyonik", "electr", "avionic")),
                       ("mekanik", ("mekanik", "mechanic", "uretim", "kompozit")),
                       ("genel", ("genel", "sponsorluk", "general"))):
        if any(w in f for w in words):
            return key
    return ""


def ekip_name(key: str, lang: str = "tr") -> str:
    e = EKIPLER.get(key) or EKIPLER["genel"]
    return e[1] if lang == "en" else e[0]


def default_request(key: str, lang: str = "tr") -> str:
    e = EKIPLER.get(key) or EKIPLER["genel"]
    return e[3] if lang == "en" else e[2]
