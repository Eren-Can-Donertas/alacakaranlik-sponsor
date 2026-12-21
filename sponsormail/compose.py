"""Şablonlar, ekler, taslaklar, onay snapshot'ı ve MIME üretimi."""
from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import shutil
import uuid
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime, formataddr
from pathlib import Path

from .db import Database, get_profile
from .institutions import email_domain, sendable_reason
from .paths import PathError, Paths
from .team import default_request, ekip_key, ekip_name, get_team
from .timeutil import now_iso, now_utc

LOCKED_STATES = ("queued", "sending", "accepted", "uncertain")

_SUBJ_TR = "Sponsorluk ve İş Birliği Talebi — {universite} {takim} ({proje})"
_SUBJ_EN = "Sponsorship and Partnership Request — {takim_en}, {universite_en} ({proje})"

BUILTIN_TEMPLATES = [
    ("İlk mail (Türkçe)", "tr", "first", _SUBJ_TR,
     "{hitap}\n\n"
     "Ben {ad_soyad}, {universite} {takim} {ekip} ekibinden yazıyorum. Takımımız, 2027'de {yarismalar} "
     "yarışmalarına katılmayı hedefleyen {proje} adlı otonom sabit kanatlı insansız hava aracını geliştiriyor. "
     "Bilgisayar, elektrik-elektronik ve mekanik ekiplerimiz tasarım, simülasyon ve test çalışmalarını tek bir "
     "mühendislik planı içinde yürütüyor.\n\n"
     "Sizinle özellikle şu konuda iş birliği yapmak isteriz: {talep}\n\n"
     "Destek; nakdî katkı, ürün veya malzeme, üretim ya da test hizmeti veya teknik mentorluk şeklinde olabilir. "
     "Karşılığında desteğinizi web sitemizde ve sosyal medya hesaplarımızda duyurabilir, onaylı sunum ve tanıtım "
     "materyallerimizde logonuza yer verebilir, ekibimizle teknik bir tanışma oturumu düzenleyebiliriz. "
     "Ayrıntıları sizinle birlikte belirlemek isteriz.\n\n"
     "{ek_cumlesi} Uygun görürseniz kısa bir tanışma görüşmesi yapmaktan memnuniyet duyarız.\n\n"
     "{cc_cumlesi}\n\n"
     "Saygılarımla,\n{imza}"),
    ("First email (English)", "en", "first", _SUBJ_EN,
     "{hitap}\n\n"
     "My name is {ad_soyad}, a member of the {ekip} sub-team of the {takim_en} at {universite_en}. "
     "Our team is developing {proje}, an autonomous fixed-wing unmanned aerial vehicle, with the goal of competing "
     "in {yarismalar} in 2027. Our computer, electrical-electronics and mechanical teams carry out design, "
     "simulation and testing under a single engineering plan.\n\n"
     "In particular, we would like to work with you on the following: {talep}\n\n"
     "Support could take the form of a financial contribution, products or materials, manufacturing or testing "
     "services, or technical mentoring. In return, we can announce your support on our website and social media, "
     "feature your logo in approved presentations and promotional materials, and organise a technical session "
     "with our team. We would be glad to agree on the details together.\n\n"
     "{ek_cumlesi} If convenient, we would be happy to arrange a short introductory call.\n\n"
     "{cc_cumlesi}\n\n"
     "Kind regards,\n{imza}"),
    ("Hatırlatma (Türkçe)", "tr", "reminder", "Hatırlatma: " + _SUBJ_TR,
     "{hitap}\n\n"
     "Bir süre önce {proje} İHA projemiz için sponsorluk ve iş birliği talebimizi iletmiştik. Yoğunluğunuzu "
     "anlıyoruz; talebimizi kısaca hatırlatmak istedik.\n\n"
     "Değerlendirme imkânınız olursa çok seviniriz. Olumsuz da olsa kısa bir dönüşünüz planlama yapmamızı "
     "kolaylaştırır.\n\n"
     "{cc_cumlesi}\n\n"
     "Saygılarımla,\n{imza}"),
    ("Reminder (English)", "en", "reminder", "Follow-up: " + _SUBJ_EN,
     "{hitap}\n\n"
     "Some time ago we wrote to you about sponsorship and partnership for our {proje} UAV project. We understand "
     "you are busy and just wanted to follow up briefly.\n\n"
     "We would be grateful if you could consider our request. Even a short negative reply would help us plan.\n\n"
     "{cc_cumlesi}\n\n"
     "Kind regards,\n{imza}"),
    ("Yanıt (Türkçe)", "tr", "reply",
     "Re: {onceki_konu}",
     "{hitap}\n\n"
     "Dönüşünüz için çok teşekkür ederiz.\n\n"
     "[Buraya yanıtınızı yazın.] {ek_cumlesi}\n\n"
     "Saygılarımla,\n{imza}"),
    ("Reply (English)", "en", "reply",
     "Re: {onceki_konu}",
     "{hitap}\n\n"
     "Thank you very much for your reply.\n\n"
     "[Write your answer here.] {ek_cumlesi}\n\n"
     "Kind regards,\n{imza}"),
]

PLACEHOLDER_HELP = ("{hitap} {kurum} {ad_soyad} {ekip} {takim} {universite} {proje} {yarismalar} {talep} "
                    "{ek_cumlesi} {cc_cumlesi} {takim_eposta} {web} {instagram} {imza} {telefon_satiri} "
                    "{onceki_konu} (İngilizce: {takim_en} {universite_en})")

_ATTACH_WORDS = re.compile(r"\b(ekte|ektedir|ekteki|ekinde|ekli|ekimde|ek olarak sunuyorum|attached|enclosed|"
                           r"attachment|attachments)\b", re.I)
_PLACEHOLDER_LEFT = re.compile(r"\[[^\]\n]{3,80}\]|\{[a-z_]+\}")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d[\s().-]?){10,13}(?!\d)")


def seed_templates(db: Database) -> None:
    """Yerleşik şablonları (takımın ortak metinleri) güncel sürüme getirir. Kullanıcının kendi şablonlarına
    dokunulmaz; yerleşik bir şablonu düzenleyen kullanıcı aslında kendi kopyasını oluşturur."""
    names = [t[0] for t in BUILTIN_TEMPLATES]
    with db.tx():
        for name, lang, kind, subj, body in BUILTIN_TEMPLATES:
            ex = db.one("SELECT * FROM templates WHERE builtin=1 AND name=?", (name,))
            if ex is None:
                db.x("INSERT INTO templates(name, language, kind, subject, body, builtin, updated_at) "
                     "VALUES(?,?,?,?,?,1,?)", (name, lang, kind, subj, body, now_iso()))
            elif (ex["language"], ex["kind"], ex["subject"], ex["body"]) != (lang, kind, subj, body):
                db.x("UPDATE templates SET language=?, kind=?, subject=?, body=?, updated_at=? WHERE id=?",
                     (lang, kind, subj, body, now_iso(), ex["id"]))
        db.x(f"DELETE FROM templates WHERE builtin=1 AND name NOT IN ({','.join('?' * len(names))})", names)


def salutation(inst, lang: str) -> str:
    """Yetkili adı yoksa isim uydurulmaz; "Sayın Yetkili," kullanılır."""
    cn = (inst["contact_name"] or "").strip()
    if lang == "en":
        return f"Dear {cn}," if cn else "Dear Sir or Madam,"
    return f"Sayın {cn}," if cn else "Sayın Yetkili,"


def team_cc(db: Database, to_email: str = "") -> list[str]:
    """Her maile CC olarak eklenecek takım adresi (alıcının kendisiyse eklenmez)."""
    from .institutions import normalize_email
    t = (get_team(db).get("team_email") or "").strip()
    if not t or normalize_email(t) == normalize_email(to_email):
        return []
    return [t]


def _sentence(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    if t and t[-1] not in ".!?…":
        t += "."
    return t


def request_text(db: Database, inst, lang: str) -> str:
    """Firmaya özel somut talep (listeden). Yoksa firmanın/üyenin ekibine göre genel talep."""
    if lang != "en" and (inst["request_text"] or "").strip():
        return _sentence(inst["request_text"])
    key = ekip_key(inst["team_area"]) or get_profile(db).get("ekip") or "genel"
    return _sentence(default_request(key, lang))


def signature(db: Database, lang: str) -> str:
    p, t = get_profile(db), get_team(db)
    en = lang == "en"
    role = (p.get("role") or "").strip() or (f"{ekip_name(p.get('ekip'), lang)} Team Member" if en
                                             else f"{ekip_name(p.get('ekip'), lang)} Ekibi Üyesi")
    team = f"{t['team_name_en']}, {t['university_en']}" if en else f"{t['university']} {t['team_name']}"
    lines = [p["full_name"], f"{role} — {team}"]
    web = " · ".join(x for x in (t.get("website"), t.get("instagram")) if x)
    if web:
        lines.append(web)
    if t.get("team_email"):
        lines.append(("Team e-mail: " if en else "Takım e-postası: ") + t["team_email"])
    if p.get("include_phone") and (p.get("phone") or "").strip():
        lines.append(("Phone: " if en else "Tel: ") + p["phone"].strip())
    return "\n".join(lines)


def render(text: str, db: Database, inst, lang: str, has_attachments: bool, prev_subject: str = "") -> str:
    p, t = get_profile(db), get_team(db)
    en = lang == "en"
    phone_line = ""
    if p.get("include_phone") and (p.get("phone") or "").strip():
        phone_line = "\n" + ("Phone: " if en else "Tel: ") + p["phone"].strip()
    if has_attachments:
        ek = "Our project documents are attached." if en else "Projemizi tanıtan dosyalarımız ektedir."
    else:
        ek = ("We would be happy to send our project file and technical report on request." if en else
              "İsterseniz proje dosyamızı ve teknik raporumuzu memnuniyetle iletebiliriz.")
    cc = ""
    if team_cc(db, inst["email"] or ""):
        cc = (f"Our team's shared address ({t['team_email']}) is copied for reference; we would appreciate it if you "
              "kept it in your replies." if en else
              f"Takımımızın ortak e-posta adresi ({t['team_email']}) bilgi amaçlı olarak CC'dedir; dönüşlerinizde bu "
              "adresi de eklerseniz seviniriz.")
    vals = {
        "hitap": salutation(inst, lang), "kurum": inst["name"] or "", "ad_soyad": p["full_name"],
        "ekip": ekip_name(p.get("ekip"), lang), "takim": t["team_name"], "takim_en": t["team_name_en"],
        "universite": t["university"], "universite_en": t["university_en"], "proje": t["project"],
        "yarismalar": t["competitions_en"] if en else t["competitions"], "talep": request_text(db, inst, lang),
        "ek_cumlesi": ek, "cc_cumlesi": cc, "takim_eposta": t.get("team_email", ""), "web": t.get("website", ""),
        "instagram": t.get("instagram", ""), "imza": signature(db, lang), "telefon_satiri": phone_line,
        "onceki_konu": prev_subject,
    }
    out = re.sub(r"\{([a-z_]+)\}", lambda m: str(vals.get(m.group(1), m.group(0))), text)
    return re.sub(r"\n{3,}", "\n\n", out)


# --- ekler ---------------------------------------------------------------------
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def add_attachment(db: Database, paths: Paths, src: Path, kind: str = "diger") -> int:
    """Dosyayı proje içindeki ekler dizinine kopyalar (zaten oradaysa yalnız kaydeder)."""
    src = Path(src)
    if not src.is_file():
        raise PathError(f"Dosya bulunamadı: {src}")
    real = Path(src).resolve()
    try:
        real.relative_to(paths.attachments.resolve())
        dest = real
    except ValueError:
        safe_name = re.sub(r"[^\w.\- ()ğüşıöçĞÜŞİÖÇ]", "_", src.name).strip() or "ek"
        dest = paths.attachments / safe_name
        n = 1
        while dest.exists() and _sha256(dest) != _sha256(src):
            dest = paths.attachments / f"{Path(safe_name).stem}_{n}{Path(safe_name).suffix}"
            n += 1
        if not dest.exists():
            shutil.copy2(src, dest)
    rel = paths.rel(dest)
    ex = db.one("SELECT id FROM attachments WHERE rel_path=?", (rel,))
    sha, size = _sha256(dest), dest.stat().st_size
    if ex:
        db.x("UPDATE attachments SET size=?, sha256=?, kind=? WHERE id=?", (size, sha, kind, ex["id"]))
        return ex["id"]
    return db.x("INSERT INTO attachments(rel_path, filename, size, sha256, kind, added_at) VALUES(?,?,?,?,?,?)",
                (rel, dest.name, size, sha, kind, now_iso())).lastrowid


def check_attachment(paths: Paths, rel_path: str, sha256: str | None = None) -> tuple[Path | None, str]:
    """(gerçek yol, hata). Proje dışına çıkan yol/symlink ve eksik/değişmiş dosya reddedilir."""
    try:
        real = paths.resolve_inside(paths.data / rel_path, paths.attachments)
    except PathError:
        return None, f"Ek proje ek dizininin dışında: {rel_path}"
    if not real.is_file():
        return None, f"Ek dosyası bulunamadı: {Path(rel_path).name}"
    if sha256 and _sha256(real) != sha256:
        return None, f"Ek dosyası onaydan sonra değişmiş: {Path(rel_path).name}"
    return real, ""


def draft_attachments(db: Database, draft_id: int) -> list:
    return db.q("SELECT a.* FROM attachments a JOIN draft_attachments d ON d.attachment_id=a.id "
                "WHERE d.draft_id=? ORDER BY a.filename", (draft_id,))


# --- taslaklar -------------------------------------------------------------------
def create_draft(db: Database, inst_id: int, *, kind: str = "first", template_id: int | None = None,
                 subject: str | None = None, body: str | None = None, source: str = "template",
                 attachment_ids: list[int] | None = None, language: str | None = None,
                 reply_to_message_id: str | None = None, prev_subject: str = "") -> int:
    inst = db.one("SELECT * FROM institutions WHERE id=?", (inst_id,))
    lang = language or inst["language"] or "tr"
    att = list(attachment_ids or [])
    if subject is None or body is None:
        t = (db.one("SELECT * FROM templates WHERE id=?", (template_id,)) if template_id else None) or \
            db.one("SELECT * FROM templates WHERE language=? AND kind=? ORDER BY builtin, id DESC LIMIT 1", (lang, kind)) or \
            db.one("SELECT * FROM templates WHERE kind=? ORDER BY id LIMIT 1", (kind,))
        subject = render(t["subject"], db, inst, lang, bool(att), prev_subject)
        body = render(t["body"], db, inst, lang, bool(att), prev_subject)
    now = now_iso()
    with db.tx():
        cur = db.x("INSERT INTO drafts(institution_id, kind, language, to_email, subject, body, source, base_subject, "
                   "base_body, reply_to_message_id, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (inst_id, kind, lang, inst["email"].strip(), subject, body, source, subject, body,
                    reply_to_message_id, now, now))
        did = cur.lastrowid
        for a in att:
            db.x("INSERT OR IGNORE INTO draft_attachments(draft_id, attachment_id) VALUES(?,?)", (did, a))
    return did


def snapshot_of(db: Database, draft) -> dict:
    atts = [{"id": a["id"], "rel_path": a["rel_path"], "filename": a["filename"], "size": a["size"],
             "sha256": a["sha256"]} for a in draft_attachments(db, draft["id"])]
    return {"to": draft["to_email"].strip(), "cc": team_cc(db, draft["to_email"]), "subject": draft["subject"],
            "body": draft["body"], "attachments": atts, "kind": draft["kind"],
            "reply_to": draft["reply_to_message_id"] or ""}


def snapshot_hash(snap: dict) -> str:
    return hashlib.sha256(json.dumps(snap, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def update_draft(db: Database, draft_id: int, *, subject: str | None = None, body: str | None = None,
                 to_email: str | None = None, attachment_ids: list[int] | None = None,
                 source: str | None = None, keep_base: bool = True) -> bool:
    """Taslağı günceller. Konu/gövde/alıcı/ek değişirse mevcut onay GEÇERSİZ olur.
    Onayın bozulup bozulmadığını döndürür."""
    with db.tx():
        d = db.one("SELECT * FROM drafts WHERE id=?", (draft_id,))
        if d["send_status"] in LOCKED_STATES:
            raise ValueError("Kuyruktaki veya gönderilmiş taslak değiştirilemez. Önce kuyruktan çıkarın.")
        sets, vals = ["updated_at=?"], [now_iso()]
        if subject is not None:
            sets.append("subject=?"); vals.append(subject)
        if body is not None:
            sets.append("body=?"); vals.append(body)
        if to_email is not None:
            sets.append("to_email=?"); vals.append(to_email.strip())
        if source:
            sets.append("source=?"); vals.append(source)
        if not keep_base:
            sets += ["base_subject=?", "base_body=?"]; vals += [d["subject"], d["body"]]
        db.x(f"UPDATE drafts SET {', '.join(sets)} WHERE id=?", (*vals, draft_id))
        if attachment_ids is not None:
            db.x("DELETE FROM draft_attachments WHERE draft_id=?", (draft_id,))
            for a in attachment_ids:
                db.x("INSERT OR IGNORE INTO draft_attachments(draft_id, attachment_id) VALUES(?,?)", (draft_id, a))
        return revalidate_approval(db, draft_id)


def revalidate_approval(db: Database, draft_id: int) -> bool:
    """Onaylı taslağın içeriği snapshot'tan farklıysa onayı düşürür. Düştüyse True."""
    d = db.one("SELECT * FROM drafts WHERE id=?", (draft_id,))
    if not d["approved_hash"]:
        return False
    if snapshot_hash(snapshot_of(db, d)) == d["approved_hash"]:
        return False
    db.x("UPDATE drafts SET approved_at=NULL, approved_hash=NULL, approval_snapshot=NULL, "
         "send_status='needs_review', review_note='Onaydan sonra içerik değişti; yeniden onay gerekli.' WHERE id=?",
         (draft_id,))
    return True


def validate_draft(db: Database, paths: Paths, d) -> str:
    """Onay/gönderim öncesi kontroller. Sorun yoksa ''."""
    inst = db.one("SELECT * FROM institutions WHERE id=?", (d["institution_id"],))
    from .institutions import validate_email, normalize_email
    if not (get_profile(db).get("full_name") or "").strip():
        return "Adın soyadın girilmemiş (Ayarlar > Ben). İmza ve gönderen adı için gerekli."
    st, warn = validate_email(d["to_email"])
    if st in ("missing", "invalid"):
        return warn
    for cc in team_cc(db, d["to_email"]):
        if validate_email(cc)[0] != "ok":
            return f"Takım e-posta adresi (CC) geçersiz: {cc} — Ayarlar > Takım ekranından düzeltin"
    if not d["subject"].strip() or not d["body"].strip():
        return "Konu veya gövde boş"
    if "\n" in d["subject"] or "\r" in d["subject"]:
        return "Konu satırında satır sonu olamaz"
    reason = sendable_reason(db, inst, d["kind"])
    if reason and not (d["send_status"] in LOCKED_STATES):
        return reason
    if normalize_email(d["to_email"]) != inst["email_norm"]:
        from .institutions import is_suppressed, prior_sends
        if is_suppressed(db, normalize_email(d["to_email"])):
            return "Bu adres 'yeniden iletişim kurma' listesinde"
        if d["kind"] == "first" and prior_sends(db, normalize_email(d["to_email"])):
            return "Bu adrese daha önce gönderim yapılmış (mükerrer başvuru)"
    atts = draft_attachments(db, d["id"])
    for a in atts:
        _p, err = check_attachment(paths, a["rel_path"], a["sha256"])
        if err:
            return err
    if not atts and _ATTACH_WORDS.search(d["body"]):
        return "Metin bir ekten söz ediyor ama taslağa ek seçilmemiş"
    m = _PLACEHOLDER_LEFT.search(d["body"]) or _PLACEHOLDER_LEFT.search(d["subject"])
    if m:
        return f"Metinde doldurulmamış yer tutucu var: {m.group(0)}"
    p = get_profile(db)
    if not p.get("include_phone") and _PHONE_RE.search(d["body"]):
        return "Metinde telefon numarası görünüyor (profilde telefon ekleme kapalı)"
    return ""


def approve_draft(db: Database, paths: Paths, draft_id: int) -> str:
    """Kullanıcı onayı: o anki alıcı/konu/gövde/ek snapshot'ını dondurur. Hata metni veya ''."""
    with db.tx():
        d = db.one("SELECT * FROM drafts WHERE id=?", (draft_id,))
        if d["send_status"] in LOCKED_STATES:
            return "Taslak zaten kuyrukta veya gönderilmiş"
        err = validate_draft(db, paths, d)
        if err:
            db.x("UPDATE drafts SET send_status='needs_review', review_note=?, approved_at=NULL, approved_hash=NULL, "
                 "approval_snapshot=NULL WHERE id=?", (err, draft_id))
            return err
        snap = snapshot_of(db, d)
        db.x("UPDATE drafts SET approved_at=?, approved_hash=?, approval_snapshot=?, send_status='approved', "
             "review_note='' WHERE id=?",
             (now_iso(), snapshot_hash(snap), json.dumps(snap, ensure_ascii=False), draft_id))
    return ""


def unapprove_draft(db: Database, draft_id: int) -> None:
    db.x("UPDATE drafts SET approved_at=NULL, approved_hash=NULL, approval_snapshot=NULL, send_status='draft' "
         "WHERE id=? AND send_status IN ('approved','needs_review')", (draft_id,))


def delete_draft(db: Database, draft_id: int) -> None:
    with db.tx():
        d = db.one("SELECT send_status FROM drafts WHERE id=?", (draft_id,))
        if d and db.one("SELECT 1 FROM outbox WHERE draft_id=?", (draft_id,)):
            raise ValueError("Kuyruğa girmiş taslak silinemez (gönderim kaydı korunur).")
        db.x("DELETE FROM draft_attachments WHERE draft_id=?", (draft_id,))
        db.x("DELETE FROM drafts WHERE id=?", (draft_id,))


# --- MIME -----------------------------------------------------------------------
def new_message_id(from_email: str) -> str:
    dom = email_domain(from_email.lower()) or "localhost"
    return f"{uuid.uuid4().hex}.sponsormail@{dom}"


def build_mime(paths: Paths, snap: dict, *, from_name: str, from_email: str, message_id: str,
               references: list[str] | None = None) -> bytes:
    """Onay snapshot'ından TEK alıcılı ileti üretir. Ek eksik/değişmişse ValueError."""
    msg = EmailMessage(policy=SMTP)
    msg["From"] = formataddr((from_name, from_email))
    msg["To"] = snap["to"]
    if snap.get("cc"):
        msg["Cc"] = ", ".join(snap["cc"])
    msg["Subject"] = snap["subject"]
    msg["Date"] = format_datetime(now_utc())
    msg["Message-ID"] = f"<{message_id}>"
    if snap.get("reply_to"):
        msg["In-Reply-To"] = f"<{snap['reply_to']}>"
        refs = [r for r in (references or []) if r] + [snap["reply_to"]]
        msg["References"] = " ".join(f"<{r}>" for r in dict.fromkeys(refs))
    msg.set_content(snap["body"].replace("\r\n", "\n"), subtype="plain", charset="utf-8", cte="quoted-printable")
    for a in snap.get("attachments", []):
        real, err = check_attachment(paths, a["rel_path"], a["sha256"])
        if err:
            raise ValueError(err)
        ctype, _ = mimetypes.guess_type(a["filename"])
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(real.read_bytes(), maintype=maintype, subtype=subtype, filename=a["filename"])
    return msg.as_bytes()
