"""Kurum listesi: normalizasyon, adres doğrulama, CSV/XLSX içe aktarma, tekrar tespiti, dışa aktarma."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .db import APP_STATUS, Database
from .paths import Paths
from .timeutil import display, now_iso, parse_user_date

FREE_DOMAINS = {
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.com.tr", "outlook.com", "outlook.com.tr",
    "live.com", "msn.com", "yahoo.com", "yahoo.com.tr", "icloud.com", "me.com", "yandex.com",
    "yandex.com.tr", "mynet.com", "windowslive.com", "proton.me", "protonmail.com", "aol.com",
}
_DOMAIN_TYPOS = {
    "gmial.com": "gmail.com", "gamil.com": "gmail.com", "gmai.com": "gmail.com", "gmail.co": "gmail.com",
    "gmail.con": "gmail.com", "gnail.com": "gmail.com", "gmaill.com": "gmail.com",
    "hotmial.com": "hotmail.com", "hotmal.com": "hotmail.com", "hotmail.con": "hotmail.com",
    "outlok.com": "outlook.com", "outloo.com": "outlook.com", "yaho.com": "yahoo.com",
    "yahooo.com": "yahoo.com",
}
_BAD_TLDS = {"con", "cmo", "ocm", "comm", "coom", "og", "ogr", "nte", "ent", "rt", "t", "c", "co m"}
_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
                       r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$")

ADDRESS_CONFIRMED = "Kullanıcı doğruladı"

FIELDS = {
    "name": "Firma / kurum",
    "email": "E-posta",
    "assignee": "Sorumlu (görevli üye)",
    "request_text": "Somut talep (maile girer)",
    "team_area": "İlgili ekip",
    "contact_name": "Yetkili adı",
    "contact_title": "Yetkili unvanı",
    "language": "Dil",
    "support_type": "Destek türü",
    "priority": "Öncelik",
    "app_status": "İletişim durumu",
    "last_contact_at": "Son temas tarihi",
    "website": "Web sitesi",
    "phone": "Telefon",
    "source_url": "Kaynak / doğrulama URL",
    "note": "Not",
    "history_info": "Geçmiş temas bilgisi",
}
# Kolon başlığı eşanlamlıları: başlıklar karşılaştırılmadan önce _hnorm ile sadeleştirilir
# (Türkçe karakter, büyük/küçük harf ve noktalama farkı önemsizdir). Her alanda soldaki daha önceliklidir.
_SYNONYMS = {
    "name": ["sirket kurum", "firma kurum", "kurum", "firma", "sirket", "firma adi", "sirket adi", "kurum adi",
             "kurulus", "vakif", "institution", "organization", "organisation", "company", "name", "ad", "isim"],
    "email": ["kurumsal e posta", "kurumsal eposta", "e posta", "eposta", "email", "e mail", "mail",
              "mail adresi", "e posta adresi", "kaynak e posta", "iletisim e posta", "resmi kanal"],
    "assignee": ["gorevli ekip uyesi", "sorumlu", "gorevli", "sorumlu kisi", "sorumlu uye", "atanan kisi",
                 "atanan uye", "assignee", "owner"],
    "request_text": ["somut sponsorluk talebi", "somut talep yaklasim", "somut talep miktar", "somut talep",
                     "talep", "sponsorluk talebi"],
    "team_area": ["ilgili ekip", "atanan ekip", "ekip"],
    "contact_name": ["yetkili", "yetkili adi", "ilgili kisi", "iletisim kisisi", "kisi", "contact",
                     "contact name", "ad soyad"],
    "contact_title": ["unvan", "yetkili unvani", "title", "pozisyon"],
    "language": ["dil", "language", "lang"],
    "support_type": ["destek turu", "destek", "support type", "tur"],
    "priority": ["oncelik", "kaynak onceligi", "priority"],
    "app_status": ["iletisim durumu", "durum", "mevcut durum", "status", "basvuru durumu", "kaynak durumu"],
    "last_contact_at": ["son temas tarihi", "son temas", "ilk temas tarihi", "gonderim tarihi", "last contact",
                        "tarih", "date"],
    "website": ["resmi website", "website", "web sitesi", "web site", "web", "site"],
    "phone": ["telefon", "kaynak telefon", "tel", "phone"],
    "source_url": ["iletisim dogrulama kaynagi url", "dogrulama url", "kaynak url", "url", "link", "kaynak"],
    "note": ["not", "notlar", "kurum notu", "note", "notes", "aciklama"],
    "history_info": ["gecmis", "gecmis basvuru", "gecmis basvuru bilgisi", "history"],
}
_STATUS_SYNONYMS = {
    "not_sent": ["", "-", "yeni", "gonderilmedi", "henuz gonderilmedi", "henuz yazilmadi", "new", "not sent",
                 "arastirildi", "arastiriliyor", "dogrulandi", "atanacak", "aday", "potansiyel"],
    "awaiting": ["gonderildi", "yanit bekleniyor", "yanit bekliyor", "bekleniyor", "cevap bekleniyor", "sent",
                 "awaiting", "basvuruldu", "yanit yok", "ilk temas gonderildi", "mail atildi", "mail gonderildi",
                 "iletisime gecildi", "yazildi"],
    "auto_reply": ["otomatik yanit", "auto reply", "otomatik"],
    "redirected": ["yonlendirme", "yonlendirildi", "redirected"],
    "docs_requested": ["belge istendi", "belge bekliyor", "belge bekleniyor", "ek bilgi istendi",
                       "ek bilgi belge istendi", "documents requested", "dosya istendi"],
    "in_review": ["degerlendirmede", "inceleniyor", "in review"],
    "positive_interest": ["olumlu", "olumlu ilgi", "positive", "gorusme planlandi", "teklif hazirlandi",
                          "olumlu ilgi gorusme", "gorusuluyor", "toplanti planlandi"],
    "support_confirmed": ["sponsor oldu", "sponsor oldu kesin destek", "destek verdi", "destek sagladi",
                          "destek onayi", "acik destek onayi", "anlasma yapildi", "destek alindi", "confirmed"],
    "negative": ["olumsuz", "ret", "reddedildi", "red", "negative", "rejected"],
    "withdrawn": ["vazgecildi", "yazma", "yeniden yazma", "yeniden iletisim kurma", "tekrar yazma",
                  "do not contact", "withdrawn", "vazgecildi yeniden yazma", "vazgecildi yeniden iletisim kurma"],
}


def fold(s: str) -> str:
    """Türkçe duyarlı küçük harf + aksan temizliği (karşılaştırma için)."""
    s = (s or "").replace("İ", "i").replace("I", "ı").lower().replace("ı", "i")
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def normalize_email(s: str | None) -> str:
    return (s or "").strip().strip("<>").strip().lower()


def email_domain(email_norm: str) -> str:
    return email_norm.rsplit("@", 1)[1] if "@" in email_norm else ""


def org_domain(email_norm: str) -> str:
    """Kurumsal alan adı (ücretsiz posta sağlayıcıları için boş)."""
    d = email_domain(email_norm)
    return "" if (not d or d in FREE_DOMAINS) else d


def normalize_name(s: str | None) -> str:
    t = fold(s or "")
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"\b(a s|as|ltd|sti|inc|llc|gmbh|san|tic|ve)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def validate_email(raw: str | None) -> tuple[str, str]:
    """('ok'|'suspicious'|'invalid'|'missing', açıklama). Adres ASLA düzeltilmez."""
    s = (raw or "").strip()
    if not s:
        return "missing", "E-posta adresi yok"
    if any(ch.isspace() for ch in s) or "," in s or ";" in s:
        return "invalid", "Adreste boşluk/virgül var (birden fazla adres olabilir)"
    if not s.isascii():
        return "invalid", "Adreste ASCII dışı (ör. Türkçe) karakter var"
    if not _EMAIL_RE.match(s) or ".." in s:
        return "invalid", "Adres biçimi geçersiz"
    dom = s.rsplit("@", 1)[1].lower()
    if dom in _DOMAIN_TYPOS:
        return "suspicious", f"Alan adı yazım hatası olabilir: '{dom}' (kastedilen '{_DOMAIN_TYPOS[dom]}' olabilir)"
    tld = dom.rsplit(".", 1)[1]
    if tld in _BAD_TLDS or len(tld) < 2 or tld.isdigit():
        return "suspicious", f"Alan adı uzantısı şüpheli: '.{tld}'"
    return "ok", ""


def _hnorm(h) -> str:
    """Başlık/durum metnini karşılaştırma için sadeleştirir: 'Şirket / kurum' -> 'sirket kurum'."""
    return re.sub(r"[^a-z0-9]+", " ", fold(str(h or ""))).strip()


def map_status(raw: str | None) -> str | None:
    f = _hnorm(raw)
    if f in APP_STATUS:
        return f
    for code, label in APP_STATUS.items():
        if _hnorm(label) == f:
            return code
    for code, syns in _STATUS_SYNONYMS.items():
        if f in syns:
            return code
    return None


def parse_priority(raw) -> int:
    """'P1'/'Yüksek' -> 1 (en önemli), 'P2'/'Orta' -> 2, 'P3'/'Düşük' -> 3, sayılar olduğu gibi. Bilinmiyorsa 0."""
    f = _hnorm(raw)
    if not f:
        return 0
    m = re.fullmatch(r"p ?(\d+)", f)
    if m:
        return int(m.group(1))
    named = {"yuksek": 1, "kritik": 1, "high": 1, "orta": 2, "medium": 2, "dusuk": 3, "low": 3}
    if f in named:
        return named[f]
    try:
        return int(float(str(raw).replace(",", ".")))
    except ValueError:
        return 0


def _name_tokens(s: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", fold(s or "")) if t]


def assignee_matches(assignee: str | None, full_name: str | None) -> bool:
    """Listedeki sorumlu adı bu kullanıcıyı mı gösteriyor? 'Deniz', 'Deniz Y.', 'deniz yılmaz' ->
    'Deniz Yılmaz' ile eşleşir. Birden çok kişi yazılmışsa (virgül, /, ve) herhangi biri yeterlidir."""
    me = _name_tokens(full_name or "")
    if not me:
        return False
    for part in re.split(r"[,;/&+\n]| ve | and ", (assignee or "").replace("İ", "i")):
        toks = _name_tokens(part)
        # ilk ad birebir aynı olmalı; varsa diğer parçalar (soyad, baş harf) adın bir parçasıyla başlamalı
        if toks and toks[0] == me[0] and all(any(m.startswith(t) for m in me[1:]) for t in toks[1:]):
            return True
    return False


def map_language(raw: str | None) -> str:
    f = fold(str(raw or "")).strip()
    return "en" if f in ("en", "eng", "english", "ingilizce") else "tr"


# --- tablo okuma -------------------------------------------------------------
def list_sheets(path: Path) -> list[str]:
    if Path(path).suffix.lower() != ".xlsx":
        return []
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def read_table(path: Path, sheet: str | None = None) -> tuple[list[str], list[list[str]]]:
    """Başlık satırı + veri satırları. Kaynak dosya yalnız okunur."""
    path = Path(path)
    rows: list[list] = []
    if path.suffix.lower() == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb[sheet] if sheet else wb[wb.sheetnames[0]]
            for r in ws.iter_rows(values_only=True):
                rows.append(["" if v is None else v for v in r])
        finally:
            wb.close()
    else:
        raw = path.read_bytes()
        text = None
        for enc in ("utf-8-sig", "cp1254", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
            delim = dialect.delimiter
        except csv.Error:
            delim = ";" if sample.count(";") > sample.count(",") else ","
        rows = [list(r) for r in csv.reader(io.StringIO(text), delimiter=delim)]
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        return [], []
    # Başlık her zaman ilk satır değildir (ör. üstte başlık/açıklama satırları olan takip tabloları):
    # ilk 15 satırdan en çok bilinen kolon adı içereni başlık say.
    hi, best = 0, 0
    for i, r in enumerate(rows[:15]):
        score = len(guess_mapping([str(c) for c in r]))
        if score > best:
            hi, best = i, score
    if best < 2:
        hi = 0
    headers = [str(c).strip() for c in rows[hi]]
    width = max(len(headers), max((len(r) for r in rows[hi + 1:]), default=0))
    headers += [""] * (width - len(headers))
    data = [(list(r) + [""] * width)[:width] for r in rows[hi + 1:]]
    return headers, data


def guess_mapping(headers: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    normed = [_hnorm(h) for h in headers]
    for fld, syns in _SYNONYMS.items():
        for syn in syns:
            i = next((i for i, h in enumerate(normed) if h == syn and i not in mapping.values()), None)
            if i is not None:
                mapping[fld] = i
                break
    return mapping


def guess_sheet(path: Path) -> str | None:
    """Çok sayfalı Excel'de kurum listesi olması en olası sayfa: e-posta kolonu ve en çok satır."""
    best, best_score = None, (-1, -1, -1)
    for sh in list_sheets(path):
        try:
            headers, data = read_table(path, sh)
        except Exception:
            continue
        m = guess_mapping(headers)
        filled = sum(1 for r in data if "name" in m and str(r[m["name"]]).strip())
        score = (1 if "email" in m and "name" in m else 0, filled, len(m))
        if score > best_score:
            best, best_score = sh, score
    return best


def assignees_in(data: list[list], mapping: dict[str, int]) -> list[tuple[str, int]]:
    """Listedeki sorumlu adları ve kaçar firma atandığı (çoktan aza)."""
    from collections import Counter
    c = Counter(_cell(r, mapping, "assignee") for r in data if _cell(r, mapping, "name") or _cell(r, mapping, "email"))
    return sorted(((k, n) for k, n in c.items() if k), key=lambda x: (-x[1], x[0]))


def row_selected(row: list, mapping: dict[str, int], only_assignee: str | None) -> bool:
    """only_assignee: None -> hepsi; '' -> yalnız sorumlusu boş olanlar; ad -> yalnız o kişiye atananlar."""
    if only_assignee is None or "assignee" not in mapping:
        return True
    a = _cell(row, mapping, "assignee")
    if only_assignee == "":
        return not a
    return fold(a) == fold(only_assignee)


@dataclass
class ImportReport:
    added: int = 0
    updated: int = 0
    skipped: int = 0
    messages: list[str] = field(default_factory=list)
    batch_id: int | None = None

    def summary(self) -> str:
        return f"{self.added} eklendi, {self.updated} güncellendi, {self.skipped} atlandı"


def _cell(row: list, mapping: dict[str, int], fld: str) -> str:
    i = mapping.get(fld)
    if i is None or i >= len(row):
        return ""
    v = row[i]
    return "" if v is None else str(v).strip()


def _raw_cell(row: list, mapping: dict[str, int], fld: str):
    i = mapping.get(fld)
    return None if i is None or i >= len(row) else row[i]


def preview_rows(headers: list[str], data: list[list], mapping: dict[str, int], limit: int = 300,
                 only_assignee: str | None = None) -> list[dict]:
    out = []
    for n, row in enumerate(data, start=2):
        if len(out) >= limit:
            break
        if not row_selected(row, mapping, only_assignee):
            continue
        email = _cell(row, mapping, "email")
        state, warn = validate_email(email)
        st_raw = _cell(row, mapping, "app_status")
        st = map_status(st_raw) if "app_status" in mapping else "not_sent"
        problems = []
        if state != "ok":
            problems.append(warn)
        if st is None:
            problems.append(f"Durum tanınmadı: '{st_raw}'")
        if not _cell(row, mapping, "name"):
            problems.append("Kurum adı yok (genel hitap kullanılacak)")
        out.append({"row": n, "name": _cell(row, mapping, "name"), "email": email,
                    "contact": _cell(row, mapping, "contact_name"), "assignee": _cell(row, mapping, "assignee"),
                    "request": _cell(row, mapping, "request_text"),
                    "status": APP_STATUS.get(st or "", st_raw), "problems": "; ".join(problems)})
    return out


def import_institutions(db: Database, paths: Paths, path: Path, mapping: dict[str, int],
                        sheet: str | None = None, campaign: str = "",
                        update_existing: bool = False, only_assignee: str | None = None) -> ImportReport:
    """Liste içe aktarır. `update_existing=True` durum CSV'si modudur: eşleşen kurumun
    durumu/son teması güncellenir. Kaynak dosya değiştirilmez; bir kopyası proje içine alınır."""
    path = Path(path)
    headers, data = read_table(path, sheet)
    rep = ImportReport()
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    stored = paths.imports / f"{sha[:12]}_{path.name}"
    if not stored.exists():
        shutil.copy2(path, stored)
    now = now_iso()
    with db.tx():
        cur = db.x("INSERT INTO import_batches(kind, source_name, source_sha256, stored_copy, note, created_at) "
                   "VALUES(?,?,?,?,?,?)",
                   ("status_csv" if update_existing else "list", path.name, sha, paths.rel(stored),
                    json.dumps({"sheet": sheet, "mapping": mapping, "only_assignee": only_assignee},
                               ensure_ascii=False), now))
        rep.batch_id = cur.lastrowid
        not_mine = 0
        for n, row in enumerate(data, start=2):
            if not row_selected(row, mapping, only_assignee):
                not_mine += 1
                continue
            name = _cell(row, mapping, "name")
            email = _cell(row, mapping, "email")
            email_norm = normalize_email(email)
            state, warn = validate_email(email)
            if not name and not email:
                rep.skipped += 1
                continue
            st_raw = _cell(row, mapping, "app_status")
            status = map_status(st_raw) if "app_status" in mapping else None
            if "app_status" in mapping and status is None:
                rep.messages.append(f"Satır {n}: durum tanınmadı ('{st_raw}'), değiştirilmedi.")
            last_contact = parse_user_date(_raw_cell(row, mapping, "last_contact_at"))
            name_norm = normalize_name(name)

            existing = None
            if email_norm:
                existing = db.one("SELECT * FROM institutions WHERE email_norm=? AND campaign=?",
                                  (email_norm, campaign))
            if existing is None and not email_norm and name_norm:
                existing = db.one("SELECT * FROM institutions WHERE name_norm=? AND campaign=? AND email_norm=''",
                                  (name_norm, campaign))
            if existing is None and update_existing and name_norm:
                cands = db.q("SELECT * FROM institutions WHERE name_norm=? AND campaign=?", (name_norm, campaign))
                if len(cands) == 1 and (not email_norm or not cands[0]["email_norm"]):
                    existing = cands[0]

            if existing is not None:
                if not update_existing:
                    rep.skipped += 1
                    rep.messages.append(f"Satır {n}: {email or name} bu kampanyada zaten kayıtlı, yeniden eklenmedi.")
                    continue
                sets, vals = [], []
                if status and status != existing["app_status"]:
                    sets.append("app_status=?"); vals.append(status)
                if last_contact:
                    sets.append("last_contact_at=?"); vals.append(last_contact)
                note = _cell(row, mapping, "note")
                if note and note not in (existing["note"] or ""):
                    sets.append("note=?"); vals.append(((existing["note"] or "") + "\n" + note).strip())
                hist = _cell(row, mapping, "history_info")
                if hist:
                    sets.append("history_info=?"); vals.append(hist)
                for fld in ("assignee", "request_text", "team_area", "website", "phone"):
                    v = _cell(row, mapping, fld)
                    if fld in mapping and v != (existing[fld] or ""):
                        sets.append(f"{fld}=?"); vals.append(v)
                if sets:
                    db.x(f"UPDATE institutions SET {', '.join(sets)}, updated_at=? WHERE id=?",
                         (*vals, now, existing["id"]))
                    db.event(existing["id"], "import", f"Durum CSV'sinden güncellendi ({path.name})")
                    rep.updated += 1
                    if status == "withdrawn" and existing["email_norm"]:
                        suppress(db, existing["email_norm"], "Durum CSV: yeniden iletişim kurma")
                else:
                    rep.skipped += 1
                continue

            if state == "missing":
                rep.messages.append(f"Satır {n}: '{name}' için e-posta yok; kayıt eklendi ama gönderim yapılamaz.")
            elif state != "ok":
                rep.messages.append(f"Satır {n}: {email} — {warn}. Adres düzeltilmedi; lütfen kontrol edin.")
            prio = parse_priority(_raw_cell(row, mapping, "priority"))
            final_status = status or "not_sent"
            if final_status == "not_sent" and last_contact:
                final_status = "awaiting"          # listede temas tarihi varsa daha önce yazılmıştır
            cur = db.x(
                "INSERT INTO institutions(name, name_norm, contact_name, contact_title, email, email_norm, "
                "email_warning, language, support_type, source_url, note, priority, campaign, app_status, "
                "history_info, last_contact_at, import_batch_id, created_at, updated_at, request_text, assignee, "
                "team_area, website, phone) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (name, name_norm, _cell(row, mapping, "contact_name"), _cell(row, mapping, "contact_title"),
                 email, email_norm, warn if state != "ok" else "", map_language(_cell(row, mapping, "language")),
                 _cell(row, mapping, "support_type"), _cell(row, mapping, "source_url"),
                 _cell(row, mapping, "note"), prio, campaign, final_status,
                 _cell(row, mapping, "history_info"), last_contact, rep.batch_id, now, now,
                 _cell(row, mapping, "request_text"), _cell(row, mapping, "assignee"),
                 _cell(row, mapping, "team_area"), _cell(row, mapping, "website"), _cell(row, mapping, "phone")))
            db.event(cur.lastrowid, "import", f"Listeden içe aktarıldı ({path.name}, satır {n})")
            if final_status == "withdrawn" and email_norm:
                suppress(db, email_norm, "Liste: yeniden iletişim kurma")
            rep.added += 1
        db.x("UPDATE import_batches SET row_count=? WHERE id=?", (rep.added + rep.updated, rep.batch_id))
        flagged = refresh_duplicates(db)
    if not_mine:
        rep.messages.insert(0, f"{not_mine} satır başka bir kişiye atanmış (veya seçilen filtreye uymuyor); alınmadı.")
    if flagged:
        rep.messages.append(f"{flagged} kayıt olası tekrar nedeniyle incelemeye alındı (Firmalar > 'Tekrar incelemesi').")
    return rep


def suppress(db: Database, email_norm: str, reason: str) -> None:
    if email_norm:
        db.x("INSERT OR IGNORE INTO suppressions(email_norm, reason, created_at) VALUES(?,?,?)",
             (email_norm, reason, now_iso()))


def is_suppressed(db: Database, email_norm: str) -> bool:
    return db.one("SELECT 1 FROM suppressions WHERE email_norm=?", (email_norm,)) is not None


# --- geçmiş temas ve tekrar tespiti ---------------------------------------------
def prior_sends(db: Database, email_norm: str, exclude_outbox_id: int | None = None) -> list[dict]:
    """Bu adrese (herhangi bir hesaptan) daha önce yapılmış gönderimler: içe aktarılan
    geçmiş + bu uygulamanın kuyruğu (kabul edilen, belirsiz, gönderilmekte olan)."""
    out = []
    if not email_norm:
        return out
    for r in db.q("SELECT m.account, m.date_utc, m.subject, m.source FROM messages m "
                  "JOIN message_recipients r ON r.message_id=m.id "
                  "WHERE m.direction='out' AND r.email_norm=? ORDER BY m.date_utc", (email_norm,)):
        out.append({"account": r["account"], "at": r["date_utc"], "subject": r["subject"], "via": r["source"]})
    for r in db.q("SELECT id, from_email, created_at, state FROM outbox WHERE lower(to_email)=? "
                  "AND state IN ('queued','sending','accepted','uncertain','temp_error')", (email_norm,)):
        if r["id"] != exclude_outbox_id:
            out.append({"account": r["from_email"], "at": r["created_at"], "subject": "", "via": "kuyruk:" + r["state"]})
    return out


def refresh_duplicates(db: Database) -> int:
    """Tekrar/çakışma bayraklarını ve geçmiş temas bilgisini yeniden hesaplar.
    Hiçbir kaydı silmez veya birleştirmez. Yeni incelemeye alınan kayıt sayısını döndürür."""
    rows = db.q("SELECT * FROM institutions ORDER BY id")
    by_name: dict[tuple, list] = {}
    by_dom: dict[tuple, list] = {}
    by_email: dict[str, list] = {}
    for r in rows:
        if r["name_norm"]:
            by_name.setdefault((r["name_norm"], r["campaign"]), []).append(r)
        d = org_domain(r["email_norm"])
        if d:
            by_dom.setdefault((d, r["campaign"]), []).append(r)
        if r["email_norm"]:
            by_email.setdefault(r["email_norm"], []).append(r)
    # geçmişte yazılmış kurumsal alan adları
    hist_domains: dict[str, set] = {}
    for r in db.q("SELECT DISTINCT r.email_norm FROM message_recipients r JOIN messages m ON m.id=r.message_id "
                  "WHERE m.direction='out'"):
        d = org_domain(r["email_norm"])
        if d:
            hist_domains.setdefault(d, set()).add(r["email_norm"])
    newly = 0
    now = now_iso()
    for r in rows:
        reasons = []
        others = [o for o in by_name.get((r["name_norm"], r["campaign"]), []) if o["id"] != r["id"]]
        diff = sorted({o["email"] for o in others if o["email_norm"] != r["email_norm"]})
        if diff:
            reasons.append("Aynı kurum adı farklı adreslerle kayıtlı: " + ", ".join(diff))
        d = org_domain(r["email_norm"])
        if d:
            same = sorted({o["email"] for o in by_dom.get((d, r["campaign"]), [])
                           if o["id"] != r["id"] and o["email_norm"] != r["email_norm"]})
            if same:
                reasons.append(f"Aynı alan adına ({d}) başka kayıt var: " + ", ".join(same))
            hist = sorted(hist_domains.get(d, set()) - {r["email_norm"]})
            if hist:
                reasons.append(f"Bu kuruma ({d}) geçmişte farklı adresten yazılmış: " + ", ".join(hist))
        cross = [o for o in by_email.get(r["email_norm"], []) if o["id"] != r["id"]] if r["email_norm"] else []
        if cross:
            reasons.append("Aynı adres başka kampanyada kayıtlı: " +
                           ", ".join(sorted({o["campaign"] or "(kampanyasız)" for o in cross})))
        reason = " | ".join(reasons)
        sets, vals = [], []
        if reason and r["dup_review"] == "none":
            sets += ["dup_review='needs_review'"]
            newly += 1
        if reason != (r["dup_reason"] or "") and r["dup_review"] != "cleared":
            sets.append("dup_reason=?"); vals.append(reason)
            if not reason and r["dup_review"] == "needs_review":
                sets.append("dup_review='none'")
        # aynı adrese geçmişte gönderim varsa: yeni alıcı değildir
        prior = prior_sends(db, r["email_norm"])
        hist_only = [p for p in prior if not p["via"].startswith("kuyruk")]
        if hist_only:
            last = max((p["at"] or "") for p in hist_only)
            accounts = ", ".join(sorted({p["account"] for p in hist_only if p["account"]}))
            info = f"Geçmişte gönderilmiş ({accounts}; son: {display(last) or 'tarih yok'})"
            if not (r["history_info"] or "").startswith("Geçmişte gönderilmiş") or r["history_info"] != info:
                if not r["history_info"] or r["history_info"].startswith("Geçmişte gönderilmiş"):
                    sets.append("history_info=?"); vals.append(info)
            if r["app_status"] == "not_sent":
                sets.append("app_status='awaiting'")
            if last and (not r["last_contact_at"] or r["last_contact_at"] < last):
                sets.append("last_contact_at=?"); vals.append(last)
        if sets:
            db.x(f"UPDATE institutions SET {', '.join(sets)}, updated_at=? WHERE id=?", (*vals, now, r["id"]))
    return newly


def sendable_reason(db: Database, inst, kind: str = "first") -> str:
    """Bu kuruma `kind` türünde gönderim yapılamıyorsa nedenini, yapılabiliyorsa '' döndürür."""
    from .db import APP_STATUS_BLOCKS_FIRST, APP_STATUS_BLOCKS_REMINDER
    state, warn = validate_email(inst["email"])
    if state in ("missing", "invalid"):
        return warn
    if state == "suspicious" and not (inst["email_warning"] or "").startswith(ADDRESS_CONFIRMED):
        return warn + " — adresi kontrol edip Firmalar ekranında kaydederek doğrulayın"
    if is_suppressed(db, inst["email_norm"]):
        return "Bu adres 'yeniden iletişim kurma' listesinde"
    if (inst["assignee"] or "").strip():
        from .db import get_profile
        if not assignee_matches(inst["assignee"], get_profile(db).get("full_name")):
            return (f"Bu firma '{inst['assignee']}' kişisine atanmış — aynı firmaya iki kişi yazmasın diye "
                    "gönderim engellendi (Ayarlar > Ben ekranındaki adın listedekiyle uyuşmuyor olabilir)")
    if kind == "first":
        if inst["app_status"] in APP_STATUS_BLOCKS_FIRST:
            return f"Başvuru durumu '{APP_STATUS[inst['app_status']]}' — yeni alıcı değil"
        if prior_sends(db, inst["email_norm"]):
            return "Bu adrese daha önce gönderim yapılmış (mükerrer başvuru)"
        if inst["dup_review"] == "needs_review":
            return "Olası tekrar: önce inceleyip onaylayın (" + (inst["dup_reason"] or "") + ")"
    elif kind == "reminder":
        if inst["app_status"] in APP_STATUS_BLOCKS_REMINDER:
            return f"Başvuru durumu '{APP_STATUS[inst['app_status']]}' — hatırlatma gönderilmez"
        if db.one("SELECT 1 FROM messages WHERE institution_id=? AND direction='in' AND kind='human'", (inst["id"],)):
            return "Kurumdan yanıt gelmiş — hatırlatma yerine yanıt taslağı kullanın"
    else:  # reply
        if inst["app_status"] == "withdrawn":
            return "Bu kurumla yeniden iletişim kurulmayacak olarak işaretli"
    return ""


def set_app_status(db: Database, inst_id: int, status: str, note: str = "") -> None:
    assert status in APP_STATUS
    with db.tx():
        inst = db.one("SELECT * FROM institutions WHERE id=?", (inst_id,))
        db.x("UPDATE institutions SET app_status=?, updated_at=? WHERE id=?", (status, now_iso(), inst_id))
        db.event(inst_id, "status", f"Başvuru durumu: {APP_STATUS[status]}" + (f" — {note}" if note else ""))
        if status == "withdrawn":
            suppress(db, inst["email_norm"], "Kullanıcı: yeniden iletişim kurma")
            # kuyruktaki bekleyen iletileri çıkar
            for ob in db.q("SELECT id, draft_id FROM outbox WHERE institution_id=? AND state IN ('queued','temp_error')",
                           (inst_id,)):
                db.x("UPDATE outbox SET state='cancelled', updated_at=? WHERE id=?", (now_iso(), ob["id"]))
                db.x("UPDATE drafts SET send_status='cancelled' WHERE id=?", (ob["draft_id"],))


# --- güvenli dışa aktarma ---------------------------------------------------------
def safe_cell(v):
    """Formül enjeksiyonuna karşı: =,+,-,@,TAB,CR ile başlayan metni ' ile etkisizleştir."""
    if isinstance(v, str) and v and v[0] in "=+-@\t\r":
        return "'" + v
    return v


def export_rows(db: Database) -> tuple[list[str], list[list]]:
    """Ortak takip listesine kolayca işlenebilsin diye takımın kolon adları kullanılır."""
    from .db import SEND_STATUS, get_profile
    me = get_profile(db).get("full_name", "")
    acc = (db.get("account", {}) or {}).get("email", "")
    headers = ["Şirket / kurum", "Kurumsal e-posta", "Görevli ekip üyesi", "Gönderen adres", "İletişim durumu",
               "Son gönderim durumu", "Son temas tarihi", "Takip tarihi", "Son tarih", "Somut sponsorluk talebi",
               "İlgili ekip", "Öncelik", "Yetkili", "Unvan", "Dil", "Kampanya", "Destek sözü", "Para birimi",
               "Sıklık", "Alınan destek", "Alınan para birimi", "Resmî website", "Telefon", "Not",
               "Geçmiş bilgisi"]
    rows = []
    for r in db.q("SELECT i.*, (SELECT send_status FROM drafts d WHERE d.institution_id=i.id "
                  "ORDER BY d.id DESC LIMIT 1) AS last_send FROM institutions i ORDER BY i.name"):
        rows.append([r["name"], r["email"], r["assignee"] or (me if r["app_status"] != "not_sent" else ""),
                     acc if r["last_send"] in ("accepted", "uncertain") or r["app_status"] != "not_sent" else "",
                     APP_STATUS.get(r["app_status"], r["app_status"]), SEND_STATUS.get(r["last_send"] or "", ""),
                     display(r["last_contact_at"]), display(r["followup_at"], False), display(r["deadline_at"], False),
                     r["request_text"], r["team_area"], f"P{r['priority']}" if r["priority"] else "",
                     r["contact_name"], r["contact_title"], r["language"], r["campaign"],
                     "" if r["pledge_amount"] is None else r["pledge_amount"], r["pledge_currency"] or "",
                     r["pledge_frequency"] or "", "" if r["received_amount"] is None else r["received_amount"],
                     r["received_currency"] or "", r["website"], r["phone"], r["note"], r["history_info"]])
    return headers, rows


def export_status(db: Database, path: Path) -> Path:
    """Durum tablosunu .csv / .xlsx / .json olarak yazar."""
    path = Path(path)
    headers, rows = export_rows(db)
    ext = path.suffix.lower()
    if ext == ".json":
        path.write_text(json.dumps([dict(zip(headers, r)) for r in rows], ensure_ascii=False, indent=2),
                        encoding="utf-8")
    elif ext == ".xlsx":
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Durum"
        ws.append(headers)
        for r in rows:
            ws.append([safe_cell(c) for c in r])
            for c in ws[ws.max_row]:
                if isinstance(c.value, str):
                    c.data_type = "s"      # metin olarak zorla; formül olarak yorumlanmasın
        wb.save(path)
    else:
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(headers)
            for r in rows:
                w.writerow([safe_cell(c) for c in r])
    return path
